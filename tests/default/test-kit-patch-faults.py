#!/usr/bin/env python3
"""Patches: the permission bits decide whether a patch is applied, unchanged Python files are no reason to refuse one, displaced hunks are found
with few comparisons, and a remembered solution that a merge writes again is not removed. Usage: python3 -I test-kit-patch-faults.py [KIT_ROOT]"""
import contextlib
import io
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402
kit_loader.install()
from smk.base import flat  # noqa: E402
flat.KL, flat.KIT = kit_loader, KIT
from smk.cli import status  # noqa: E402
from smk.copies import merge_memory, patches  # noqa: E402
POSIX = os.name == "posix"
TEXT = "--- a/run.sh\n+++ b/run.sh\n@@ -1 +1 @@\n-old\n+new\n"
MODE = "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n"


class Patches(unittest.TestCase):
	"""One target folder per test."""

	def setUp(self):
		"""Make the target."""
		self.tmp = Path(tkit.temp_dir("kit-patches-"))
		self.top = self.tmp / "target"
		self.top.mkdir()

	def file(self, text, mode):
		"""Write run.sh with TEXT and MODE."""
		path = self.top / "run.sh"
		path.write_text(text, encoding="utf-8")
		path.chmod(mode)

	@unittest.skipUnless(POSIX, "permission bits")
	def test_the_mode_belongs_to_a_patch(self):
		"""Text and mode, or the mode alone: applied only when both are there."""
		both, only = (Path(tkit.write(str(self.tmp / name), text)) for name, text in (("both.patch", MODE + TEXT), ("only.patch", MODE)))
		for text, mode, whole, bits in (("old\n", 0o644, False, False), ("new\n", 0o644, False, False), ("new\n", 0o755, True, True), ("old\n", 0o755, False, True)):
			self.file(text, mode)
			self.assertEqual((patches.is_applied(self.top, both), patches.is_applied(self.top, only)), (whole, bits), (text, oct(mode)))

	def test_installed_exactly_as_written(self):
		"""installed() accepts a patch only when each change is at the lines and with the mode that the patch names."""
		folder = Path(tkit.temp_dir("kit-installed-"))
		top, one = "--- a/a.txt\n+++ b/a.txt\n", "@@ -1,3 +1,3 @@\n one\n-two\n+2\n three\n"
		mode = "diff --git a/a.txt b/a.txt\nold mode 100644\nnew mode 100755\n"
		new, gone = "--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+one\n", "--- a/a.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-one\n"
		no_end = top + "@@ -1 +1 @@\n-1.0\n+1.1\n\\ No newline at end of file\n"
		for text, there, why in (
				(top + one, "one\n2\nthree\n", None), (top + one, "one\n2\nthree\nfour\n", None), (top + one + top + one.replace("2", "3").replace("two", "2"), "one\n3\nthree\n", None),
				(top + "@@ -1,2 +1,3 @@\n one\n two\n+end\n", "one\ntwo\nend\n", None), (new, "one\n", None), (gone, None, None), (no_end, "1.1", None),
				(top + one, "one\ntwo\nthree\n", "line 1"), (top + one, "zero\none\n2\nthree\n", "line 1"), (top + one, None, "is missing"),
				(top + "@@ -1,2 +1,3 @@\n one\n two\n+end\n", "one\ntwo\nend\nmore\n", "line 1"), (top + "@@ -1,3 +1,2 @@\n one\n two\n-two\n", "one\ntwo\ntwo\n", "line 1"),
				(top + "@@ -2 +1,0 @@\n-two\n", "one\ntwo\nthree\n", "line 2"), (no_end, "1.1\n", "line 1"), (new, "one\nmore\n", "line 1"), (gone, "one\n", "still there"), ("", "one\n", "no change")):
			with self.subTest(text=text, there=there):
				file = folder / "a.txt"
				file.unlink(missing_ok=True)
				if there is not None:
					file.write_bytes(there.encode())
				found = patches.installed(folder, text.encode())
				self.assertEqual(found is None, why is None, found)
				self.assertIn(why or "", found or "")
		if POSIX:
			for bits, fine in ((0o755, True), (0o644, False)):
				file.write_text("one\n")
				file.chmod(bits)
				self.assertEqual(patches.installed(folder, mode.encode()) is None, fine)

	def test_a_heading_alone_joins_and_empty_lines_do_not_vanish(self):
		"""A change log patch that does not fit: a new heading without lines is added, empty lines alone are the conflict they are."""
		data = b"# Log\n\n## 1.0.0\n\n- first\n"
		joined = patches._join_changelog(data, [(40, [b"far\n"], [b"far\n", b"## 1.1.0\n"])])
		self.assertEqual(joined, b"# Log\n\n## 1.1.0\n\n## 1.0.0\n\n- first\n")
		self.assertEqual(patches._join_changelog(joined, [(40, [b"far\n"], [b"far\n", b"## 1.1.0\n"])]), joined)
		self.assertIsNone(patches._join_changelog(data, [(40, [b"## 0.9.0\n"], [b"## 0.9.0\n", b"\n"])]))

	def test_a_hunk_that_moved(self):
		"""The same results as a full search: one place, none, two, overlapping ones; and hardly any slices of the file."""
		class Lines(list):
			"""A list that counts its slices."""
			slices = 0

			def __getitem__(self, key):
				if isinstance(key, slice):
					Lines.slices += 1
				return list.__getitem__(self, key)
		block = [b"block %d\n" % n for n in range(20)]
		body = [b"line %d\n" % n for n in range(2000)]
		new = [b"changed\n"]
		with patch.object(patches, "_lines", lambda data: Lines(data.splitlines(True))):
			self.assertEqual(patches._apply(b"".join(body + block), [(5, block, new)]), b"".join(body + new))
			self.assertLess(Lines.slices, 10)
			for data, old in ((body, block), (block + body + block, block), ([b"a\n"] * 4, [b"a\n"] * 3)):
				with self.assertRaises(patches.PatchError):
					patches._apply(b"".join(data), [(1 if data is not body else 5, old, new)] if old != [b"a\n"] * 3 else [(9, old, new)])

	def test_no_diff_without_forbidden_terms(self):
		"""The search for forbidden words costs nothing without one, and still finds one."""
		states = {"a.py": (b"x\n", 0o644)}, {"a.py": (b"Secret\n", 0o644)}
		with patch.object(patches.difflib, "unified_diff", side_effect=AssertionError("not needed")):
			patches._check_terms(*states, [])
		with self.assertRaises(patches.PatchError):
			patches._check_terms(*states, ["secret"])

	def test_an_unchanged_file_is_not_compiled(self):
		"""Two patches that cancel each other on a file which never compiled: the install agrees with the dry run; a changed file is compiled."""
		(self.top / "bad.py").write_bytes(b"def (\n")
		state = {"bad.py": (b"def (\n", 0o644)}
		patches._compile_check(state, {"bad.py": "p"}, state)
		self.assertEqual(patches._install(self.top, state, dict(state), {"bad.py": "p"}), 0)
		with self.assertRaises(patches.PatchError):
			patches._install(self.top, state, {"bad.py": (b"def ((\n", 0o644)}, {"bad.py": "p"})


class Memory(unittest.TestCase):
	"""The remembered solutions of conflicts."""

	def setUp(self):
		"""A store with one old solution."""
		self.tmp = tkit.temp_dir("kit-memory-")
		state = patch.object(merge_memory, "_state", return_value=self.tmp)
		state.start()
		self.addCleanup(state.stop)
		home = patch("smk.session.home.asked_project", return_value="home")
		home.start()
		self.addCleanup(home.stop)
		self.old = dict({k: ["x\n"] for k in ("before", "base", "ours", "theirs", "after", "solution")}, path="a", job="j", date="2020-01-01", used=1)
		self.path = os.path.join(merge_memory.folder("home"), "ab" * 32 + ".json")
		merge_memory._write(self.path, self.old)

	def cli(self, *args):
		"""Run merge-memory and return its output."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			merge_memory.cli("merge-memory", list(args))
		return out.getvalue()

	def test_a_solution_written_again_stays(self):
		"""A look at the store removes no entry between the read and the write of a merge."""
		load, held = merge_memory._load, []
		locked = merge_memory._locked

		@contextlib.contextmanager
		def lock(*args):
			"""Note that the store is locked."""
			with locked(*args):
				held.append(1)
				yield
				held.pop()

		def late(path):
			"""Another process writes the entry again as soon as it can."""
			entry = load(path)
			if not held:
				merge_memory._write(path, dict(self.old, used=time.time()))
			return entry
		with patch.object(merge_memory, "_load", late), patch.object(merge_memory, "_locked", lock):
			with self.assertRaises(Exception):
				self.cli("show", "ab")
			self.assertTrue(os.path.exists(self.path))
			self.cli("show", "ab")
			merge_memory._write(self.path, self.old)
			self.assertIn("0 remembered", self.cli("list"))
		self.assertFalse(os.path.exists(self.path))

	def test_show_reads_once(self):
		"""An entry that is forgotten while it is shown is no error."""
		merge_memory._write(self.path, dict(self.old, used=time.time()))
		entries = merge_memory.entries

		def gone(*args, **kw):
			"""Another process forgets the entry after the first read."""
			found = entries(*args, **kw)
			if os.path.exists(self.path):
				os.remove(self.path)
			return found
		with patch.object(merge_memory, "entries", gone):
			self.assertIn("--- solution", self.cli("show", "ab"))


class Status(unittest.TestCase):
	"""`master.py status`."""

	def test_the_listener_line_is_read_once(self):
		"""A listener that goes away between two looks prints no `None`."""
		lines, out = iter(["listener: alive"]), io.StringIO()
		modules = {"maintenance": unittest.mock.Mock(), "machine_runs": unittest.mock.Mock(**{"other_masters_line.return_value": ""})}
		with patch.object(status.listener, "state_line", lambda: next(lines, None)), patch.object(status, "_submod", modules.get), \
		     patch.object(status.processes, "owner_state", return_value="alive"), patch.object(status, "print_chats"), \
		     patch.object(status.master_lock, "read_lock", return_value={"pid": 1}), patch.object(status.master_lock, "lock_label", return_value="x"), \
		     contextlib.redirect_stdout(out):
			status.status()
		self.assertIn("listener: alive", out.getvalue())
		self.assertNotIn("None\n", out.getvalue().replace("since None", ""))


if __name__ == "__main__":
	unittest.main()
