"""Small cases of commands and file operations: moves onto a taken name, partial copies, token rows without a time, question texts,
unread files and folders, the priority of a script button. Usage: python3 -I test-kit-release-cases.py [KIT_ROOT]"""
import contextlib
import errno
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper: keeps a direct run off the caller's folders)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
tkit.load("master")
from smk.base import platform_compat as PC  # noqa: E402
from smk.cli import item_commands as items  # noqa: E402
from smk.search import doc_keywords  # noqa: E402
from smk.session import script_runs  # noqa: E402
from smk.usage import provider_quota  # noqa: E402

POSIX = os.name != "nt"


class Base(unittest.TestCase):
	def setUp(self):
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.d = Path(temp.name).resolve()


class Moves(Base):
	@unittest.skipUnless(POSIX, "a rename over an empty folder")
	def test_a_folder_never_replaces_nor_removes_the_folder_of_another_writer(self):
		"""Another writer puts an empty folder at the name in the moment of the rename, which works or fails: that folder stays."""
		for fails in (False, True):
			with self.subTest(fails=fails):
				src, dst, theirs, rename = self.d / ("src%d" % fails), self.d / ("dst%d" % fails), [], os.rename
				src.mkdir()

				def late(a, b, *more, **k):
					if str(b) == str(dst) and not theirs:
						if dst.exists():
							rename(dst, self.d / ("reserved%d" % fails))
						dst.mkdir()
						theirs.append(dst.stat().st_ino)
						if fails:
							raise OSError("planted")
					return rename(a, b, *more, **k)
				with patch.object(os, "rename", late), contextlib.suppress(OSError):
					PC._rename_new(str(src), str(dst))
				self.assertEqual(src.exists(), bool(theirs))
				self.assertEqual(theirs or [dst.stat().st_ino], [dst.stat().st_ino])

	@unittest.skipUnless(POSIX, "a rename which never replaces")
	def test_a_taken_name_is_refused(self):
		for kind in ("file", "folder", "link"):
			for at in ("file", "folder"):
				with self.subTest(kind=kind, at=at):
					src, dst, free = (self.d / (kind + at + end) for end in ("", "-dst", "-free"))
					{"file": lambda: src.write_text("x"), "folder": src.mkdir, "link": lambda: src.symlink_to("x")}[kind]()
					dst.mkdir() if at == "folder" else dst.write_text("theirs")
					was = dst.lstat().st_ino
					with self.assertRaises(FileExistsError):
						PC._rename_new(str(src), str(dst))
					self.assertEqual((os.path.lexists(src), dst.lstat().st_ino), (True, was))
					PC._rename_new(str(src), str(free))
					self.assertEqual((os.path.lexists(src), os.path.lexists(free)), (False, True))

	@unittest.skipUnless(POSIX, "the file of another writer at an open name")
	def test_a_failed_copy_removes_no_file_of_another_writer(self):
		"""The copy cannot be written, and another writer has put a file at the new name, or puts one there at a later look at it."""
		for case in ("stat", "look"):
			with self.subTest(case=case):
				top = self.d / case
				top.mkdir()
				src, dst, put, open_, lexists = top / "src", top / "dst", [], os.open, os.path.lexists
				src.write_text("ours")

				def theirs():
					(top / "new").write_text("theirs %d" % len(put))
					os.replace(top / "new", dst)
					put.append("theirs %d" % len(put))

				def opened(path, flags, *a, **k):
					fd = open_(path, flags, *a, **k)
					if str(path) == str(dst):
						os.close(fd)
						fd = open_(path, os.O_RDONLY)	# every write to it fails
						theirs()
					return fd

				def look(path):
					found = lexists(path)
					if case == "look" and str(path) == str(dst) and not found:
						theirs()
					return found
				with patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links")), patch.object(os, "open", opened), \
				     patch.object(os, "fstat", side_effect=OSError("planted")) if case == "stat" else patch.object(os.path, "lexists", look), \
				     self.assertRaises(OSError):
					PC.move_exclusive(str(src), str(dst))
				left = [f.read_text() for f in top.iterdir()]
				self.assertEqual(sorted(left), sorted(["ours"] + put))


class Rows(unittest.TestCase):
	def test_a_row_without_a_time_never_ends_a_dated_one(self):
		row = {"provider": "p", "session": "s"}
		latest = provider_quota._latest_stats([dict(row, ts="2026-05-02T00:00:00Z", n=2), dict(row, n=0), dict(row, ts="2026-05-01T00:00:00Z", n=1)], {})
		self.assertEqual([v[2]["n"] for v in latest.values()], [2])


class Texts(Base):
	def refused(self, *args):
		"""The command line ARGS of q-add ends before anything is written."""
		with patch.object(items, "_submod", side_effect=AssertionError("written")), self.assertRaises(SystemExit) as e, \
		     contextlib.redirect_stderr(io.StringIO()):
			items.cmd_q_add("q-add", list(args))
		return str(e.exception)

	def test_refused_question_texts(self):
		picture = self.d / "sample path.png"
		picture.write_text("x")
		self.assertIn("path of a file", self.refused("--title", "T", "--", str(picture), "attached?"))
		self.assertIn("stands before --", self.refused("--title", "T", "stray", "--"))
		self.assertIn("nothing was added", self.refused("--title", "T", "--", ""))

	def test_the_length_cap_is_for_arguments_not_for_the_script(self):
		args = ["--action", "L", "d/" * 200 + "s.sh"]
		specs = items._actions(args, ())[0]
		self.assertEqual(len(specs), 1)


class Unread(Base):
	def test_a_file_which_cannot_be_asked_about_is_reported(self):
		(self.d / "a.md").write_text("x")
		real, lost = os.stat, []

		def stat(path, *a, **k):
			if str(path).endswith("a.md"):
				raise PermissionError(13, "denied", path)
			return real(path, *a, **k)
		with patch.object(os, "stat", stat):
			found = doc_keywords.documents(str(self.d), str(self.d), [], lost)
		self.assertEqual((found, len(lost)), ([], 1))


@unittest.skipUnless(POSIX, "priorities")
class Priority(unittest.TestCase):
	def test_priority_is_reset_before_the_script_starts(self):
		order = []
		rec = {"spec": {"path": "/x.sh", "args": []}, "project": "home"}

		def start(*_a, **_k):
			order.append("start")
		with patch.object(script_runs, "check", return_value=b"#!/bin/sh\n"), patch.object(script_runs, "_interpreter", return_value=("sh", [], "/bin/sh")), \
		     patch.object(script_runs, "project_folder", return_value="/"), patch.object(script_runs.subprocess, "Popen", start), \
		     patch.object(PC, "leave_background", lambda: order.append("reset") or True):
			script_runs._spawn(rec, os.path.join(tkit.temp_dir("priority-"), "output.log"))
		self.assertEqual(order, ["reset", "start"])

	def test_a_background_state_which_stays_is_said(self):
		with patch.object(PC, "leave_background", lambda: False):
			self.assertIn("background", script_runs._normal_priority())


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
