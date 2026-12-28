#!/usr/bin/env python3
"""Loss cases of `copy` / `merge-copies`, `merge-patches` and `projects add`: unreadable files, ignore changes, two writers, failed
rollback. Temp folders only. Usage: python3 -I test-kit-review-copies.py [KIT_ROOT]"""
import contextlib, hashlib, io, json, os, shutil, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper: keeps a direct run off the caller's folders)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
tkit.load("master")	# as in a running kit: merge-patches asks the work zone, which loads the providers
from smk.base import platform_compat as PC, side_files  # noqa: E402
from smk.copies import copies as C, patches as P  # noqa: E402
from smk.project import names  # noqa: E402
from smk.session import home  # noqa: E402

ROOTED = hasattr(os, "geteuid") and os.geteuid() == 0
NO_MODES = os.name == "nt" or ROOTED


class Base(unittest.TestCase):
	def setUp(self):
		self.d = Path(tempfile.mkdtemp(prefix="kit review ")).resolve()
		self.addCleanup(self._remove)
		env = patch.dict(os.environ, SESSION_MASTER_DIR=str(self.d / "state"), SESSION_MASTER_STATE_ROOT=str(self.d / "states"))
		zone = patch.dict(home.CONFIG, work_zone={"enabled": False})	# the target folders lie outside .smk
		for p in (env, zone):
			p.start()
			self.addCleanup(p.stop)
		C.M = NS(PROJECTS=None, PROJECT=str(self.d), STATE=str(self.d / "state"), CONFIG={}, status_rel=lambda k: "status",
		         read_procs=lambda: [], default_status=lambda *a, **k: "status/job.md")
		self.t, self.a = self.d / "target", self.d / "copy"
		self.t.mkdir()
		self.a.mkdir()

	def _remove(self):
		for dp, dn, _fn in os.walk(self.d):
			for n in dn:
				os.chmod(os.path.join(dp, n), 0o700)
		shutil.rmtree(self.d, ignore_errors=True)

	def both(self, rel, text="original"):
		for top in (self.t, self.a):
			(top / rel).parent.mkdir(parents=True, exist_ok=True)
			(top / rel).write_text(text)

	def info(self, *rels):
		files = {}
		for rel in rels:
			st = (self.t / rel).stat()
			os.utime(self.a / rel, ns=(st.st_atime_ns, st.st_mtime_ns))
			files[rel] = [C._sha_file(self.t / rel), st.st_size, st.st_mtime_ns, C._mode(st)]
		return dict(path=str(self.a), source=str(self.t), manifest=dict(files=files, created_ns=time.time_ns()))


class Copies(Base):
	@unittest.skipIf(NO_MODES, "needs file modes")
	def test_unreadable_folder_is_no_deletion(self):
		for mode in (0, 0o600):	# cannot list; lists but cannot stat
			with self.subTest(mode=oct(mode)):
				self.both("sub/doc")
				info = self.info("sub/doc")
				(self.a / "sub").chmod(mode)
				try:
					with self.assertRaises(C.MergeStop):
						C.scan_changes(info)
				finally:
					(self.a / "sub").chmod(0o700)

	@unittest.skipIf(NO_MODES, "needs file modes")
	def test_unreadable_new_folder_stops(self):
		(self.a / "new").mkdir()
		(self.a / "new" / "f").write_text("x")
		(self.a / "new").chmod(0)
		try:
			with self.assertRaises(C.MergeStop):
				C.scan_changes(self.info())
		finally:
			(self.a / "new").chmod(0o700)

	def test_folder_ignored_later_is_no_deletion(self):
		self.both("sub/deep/doc")
		info = self.info("sub/deep/doc")
		C.M.CONFIG = {"copies": {"ignore": ["sub"]}}
		with patch.object(C, "_cfg", lambda folder=None: {"ignore": ["sub"]}):
			self.assertEqual(C.scan_changes(info), [])

	@unittest.skipIf(NO_MODES, "needs file modes")
	def test_unreadable_target_is_not_replaced(self):
		(self.a / "doc").write_text("new in copy")
		(self.t / "doc").write_text("kept")
		info = self.info()
		changes = C.scan_changes(info)
		(self.t / "doc").chmod(0)
		try:
			with self.assertRaises(C.MergeStop):
				C.plan_merge("j", info, changes, str(self.t))
		finally:
			(self.t / "doc").chmod(0o600)

	def test_second_plan_does_not_overwrite_first(self):
		self.both("doc", "base")
		info = self.info("doc")
		plans = []
		for name in ("first", "second"):
			(self.a / "doc").write_text(name)
			plans.append(C.plan_merge(name, info, C.scan_changes(info), str(self.t))[0])
		C.apply_actions(str(self.t), plans[0])
		with self.assertRaises(C.MergeStop):
			C.apply_actions(str(self.t), plans[1])
		self.assertEqual((self.t / "doc").read_text(), "first")

	def test_same_size_edit_with_restored_time(self):
		self.both("doc", "old")
		old = time.time() - 100
		os.utime(self.t / "doc", (old, old))
		info = self.info("doc")
		info["manifest"]["created_ns"] -= 10 ** 9	# the copy was made before the edit below
		st = (self.a / "doc").stat()
		(self.a / "doc").write_text("new")
		os.utime(self.a / "doc", ns=(st.st_atime_ns, st.st_mtime_ns))
		if os.name == "nt":
			self.skipTest("no change time")
		self.assertEqual([c["kind"] for c in C.scan_changes(info)], ["M"])

	@unittest.skipIf(NO_MODES, "needs file modes")
	def test_mode_changed_after_the_plan_stops_deletion_and_rename(self):
		sha = hashlib.sha256(b"old").hexdigest()
		for actions in ([{"path": "Doc", "op": "delete", "orig": sha, "orig_mode": 0o600}],
		                [{"path": "Doc", "op": "delete", "orig": sha, "orig_mode": 0o600},
		                 {"path": "doc", "op": "write", "mode": 0o600, "data": b"new", "orig": None}]):
			(self.t / "Doc").write_bytes(b"old")
			(self.t / "Doc").chmod(0o400)
			with self.assertRaises(C.MergeStop):
				C.apply_actions(str(self.t), actions)
			self.assertEqual((self.t / "Doc").read_bytes(), b"old")
			(self.t / "Doc").chmod(0o600)
			(self.t / "Doc").unlink()

	@unittest.skipIf(NO_MODES, "needs file modes")
	def test_mode_changed_while_planning_is_not_undone(self):
		self.both("doc", "base")
		(self.t / "doc").chmod(0o600)
		info = self.info("doc")
		(self.a / "doc").write_text("new")
		changes = C.scan_changes(info)

		def late(*_a):
			(self.t / "doc").chmod(0o400)
			return b"base"
		with patch.object(C, "_base_text", late):
			actions = C.plan_merge("j", info, changes, str(self.t))[0]
		with self.assertRaises(C.MergeStop):
			C.apply_actions(str(self.t), actions)
		self.assertEqual((self.t / "doc").stat().st_mode & 0o777, 0o400)

	def test_copy_moved_away_during_the_look_is_no_deletion(self):
		self.both("doc")
		info = self.info("doc")
		walk = os.walk

		def vanish(*a, **k):
			for row in walk(*a, **k):
				os.rename(self.a, self.d / "away")
				yield row
		with patch.object(os, "walk", vanish), self.assertRaises(C.MergeStop):
			C.scan_changes(info)

	def test_a_folder_which_comes_back_is_no_deletion(self):
		"""The copy, or a folder of it, is away for a moment of the look: nothing is called deleted."""
		for case, away in (("the copy", self.a), ("a folder", self.a / "sub")):
			for when in ("listing", "files"):
				with self.subTest(case=case, when=when):
					self.both("sub/doc")
					info = self.info("sub/doc")
					walk, lstat, hidden = os.walk, os.lstat, self.d / "away"

					def listed(top, *a, **k):
						for row in walk(top, *a, **k):
							hide = when == "listing" and row[0] == str(self.a) or when == "files" and row[2] == ["doc"]
							if hide:
								os.rename(away, hidden)
							yield row
							if hide and hidden.exists() and when == "files":
								os.rename(hidden, away)

					def looked(path, *a, **k):	# back before the look at a single file
						if hidden.exists() and when == "listing":
							os.rename(hidden, away)
						return lstat(path, *a, **k)
					with patch.object(os, "walk", listed), patch.object(os, "lstat", looked) if when == "listing" and case == "the copy" else contextlib.nullcontext():
						try:
							found = C.scan_changes(info)
						except C.MergeStop:
							found = []
					if hidden.exists():
						os.rename(hidden, away)
					self.assertEqual(found, [])

	def test_a_file_the_listing_missed_is_no_deletion(self):
		self.both("doc")
		info = self.info("doc")

		def missed(*_a, **_k):
			yield str(self.a), [], []
		with patch.object(os, "walk", missed), self.assertRaises(C.MergeStop):
			C.scan_changes(info)

	def test_a_file_the_listing_missed_is_none_beside_its_hard_link(self):
		"""The missed file is one file with another entry of the copy: it is still there under its own name."""
		self.both("sub/report")
		info = self.info("sub/report")
		os.link(self.a / "sub" / "report", self.a / "sub" / "other")

		def missed(*_a, **_k):
			yield str(self.a), ["sub"], []
			yield str(self.a / "sub"), [], ["other"]
		with patch.object(os, "walk", missed), self.assertRaises(C.MergeStop):
			C.scan_changes(info)

	def test_a_name_in_other_letter_case_is_a_deletion_and_a_new_file(self):
		self.both("Doc")
		info = self.info("Doc")
		os.rename(self.a / "Doc", self.a / "doc")
		self.assertEqual([(c["path"], c["kind"]) for c in C.scan_changes(info)], [("Doc", "D"), ("doc", "A")])

	def test_a_new_file_which_is_gone_again_is_left_out(self):
		self.both("doc")
		info = self.info("doc")
		(self.a / "part").write_text("x")
		stat = os.stat

		def gone(path, *a, **k):
			if str(path).endswith("part") and k.get("follow_symlinks", True):
				raise FileNotFoundError(2, "gone", path)
			return stat(path, *a, **k)
		with patch.object(os, "stat", gone):
			self.assertEqual(C.scan_changes(info), [])

	def test_refresh_journal_is_not_the_base_of_another_job(self):
		self.assertNotEqual(C._next_base_path("worker"), C._base_zip_path("worker.next"))


class Unicode(Base):
	def test_a_name_in_other_unicode_form_is_a_rename_not_a_deletion(self):
		old, new = "r\u00e9sum\u00e9", "re\u0301sume\u0301"
		self.both(old)
		done = C._case_actions(str(self.t), [{"path": new, "op": "write"}, {"path": old, "op": "delete"}])
		self.assertEqual([(a["path"], a.get("rename")) for a in done], [(new, old)])


class Patches(Base):
	def make(self, names_):
		for n in names_:
			(self.t / n).write_text(n + "0\n")
		patch_file = self.d / "p.patch"
		patch_file.write_text("".join("--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n-%s0\n+%s1\n" % (n, n, n, n) for n in names_))
		return patch_file

	def install(self, patch_file):
		out = io.StringIO()
		with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
			try:
				P.cli("merge-patches", [str(self.t), str(patch_file)])
				return 0, out.getvalue()
			except SystemExit as ex:
				return ex.code, out.getvalue()

	def new_files(self):
		"""A patch that makes the files one and two."""
		patch_file = self.d / "new.patch"
		patch_file.write_text("".join("--- /dev/null\n+++ b/%s\n@@ -0,0 +1 @@\n+%s\n" % (n, n) for n in ("one", "two")))
		return patch_file

	def test_a_new_file_has_one_name(self):
		"""No name of a new file can be removed (a full disk): nothing has to be, the prepared file itself took the place."""
		patch_file, unlink = self.new_files(), os.unlink

		def full(path, *a, **k):
			if os.path.basename(path) in ("one", "two"):
				raise OSError(28, "No space left on device")
			return unlink(path, *a, **k)
		with patch.object(os, "unlink", full):
			code, out = self.install(patch_file)
		self.assertEqual([code] + [((self.t / n).read_text(), (self.t / n).stat().st_nlink) for n in ("one", "two")], [0, ("one\n", 1), ("two\n", 1)], out)

	def test_a_failed_write_of_new_files_names_no_originals(self):
		"""There are none: the message says so and no folder is left."""
		patch_file, place = self.new_files(), PC.place_new

		def full(src, dst):
			if str(dst) == str(self.t / "two"):
				raise OSError(28, "No space left on device")
			return place(src, dst)
		with patch.object(PC, "place_new", full):
			code, out = self.install(patch_file)
		self.assertEqual((code, (self.t / "one").read_text(), (self.t / "two").exists()), (1, "one\n", False), out)
		self.assertIn("already changed: one; these are new, there are no originals", out)
		self.assertEqual(list(self.d.rglob("new/two")), [])

	def test_edit_during_install_is_kept(self):
		patch_file = self.make(["one", "two"])
		replace = PC.replace_atomic

		def edit(src, dst):
			if str(dst).endswith("one") and Path(src).parent.name == "new":
				(self.t / "two").write_text("edited\n")
			replace(src, dst)
		with patch.object(PC, "replace_atomic", edit):
			code, out = self.install(patch_file)
		self.assertEqual(code, 1, out)
		self.assertEqual((self.t / "two").read_text(), "edited\n")
		self.assertEqual([p.read_text() for p in self.d.rglob("old/one")], ["one0\n"], out)
		self.assertIn("already changed: one;", out)

	def fail_third(self, meanwhile):
		"""Install one, sub/x and three; MEANWHILE runs when the third write fails: the output."""
		(self.t / "sub").mkdir()
		patch_file = self.make(["one", "sub/x", "three"])
		replace = PC.replace_atomic

		def fail(src, dst):
			if Path(src).parent.name == "new" and str(dst).endswith("three"):
				meanwhile()
				raise OSError("planted")
			replace(src, dst)
		with patch.object(PC, "replace_atomic", fail):
			code, out = self.install(patch_file)
		self.assertEqual(code, 1, out)
		return out

	def test_a_failed_write_keeps_the_originals_and_names_them(self):
		out = self.fail_third(lambda: None)
		kept = next(self.d.rglob("old/one")).parent
		self.assertEqual([(kept / n).read_text() for n in ("one", "sub/x", "three")], ["one0\n", "sub/x0\n", "three0\n"])
		self.assertIn("already changed: one, sub/x; the originals are kept in " + str(kept), out)

	def test_the_originals_are_kept_when_their_folder_cannot_be_looked_at(self):
		"""The disk that failed the write fails the next look too: the only originals are not removed for it."""
		real = Path.exists
		with patch.object(Path, "exists", lambda p, *a, **k: p.name != "old" and real(p, *a, **k)):
			out = self.fail_third(lambda: None)
		kept = next(self.d.rglob("old/one"))
		self.assertEqual(kept.read_text(), "one0\n")
		self.assertIn("the originals are kept in " + str(kept.parent), out)

	def test_the_first_failed_write_leaves_nothing(self):
		patch_file, replace = self.make(["one"]), PC.replace_atomic

		def fail(src, dst):
			if str(dst) == str(self.t / "one"):
				raise OSError("planted")
			replace(src, dst)
		with patch.object(PC, "replace_atomic", fail):
			code, out = self.install(patch_file)
		self.assertEqual((code, [p.name for p in self.d.rglob("old")], (self.t / "one").read_text()), (1, [], "one0\n"), out)

	def test_a_new_file_never_lands_in_what_another_writer_put_there(self):
		"""The user's folder, or a link to it, takes the name of a new folder just before it is made, with a file of the same name or without."""
		for case in ("folder", "empty") if os.name == "nt" else ("folder", "empty", "link"):
			with self.subTest(case=case):
				for old in (self.t / "new", self.d / "mine"):
					if old.is_symlink():
						old.unlink()
					shutil.rmtree(old, ignore_errors=True)
				mine, target = self.d / "mine", self.t / "new"
				mine.mkdir()
				theirs = "note" if case == "empty" else "item"
				(mine / theirs).write_text("user")
				patch_file = self.d / "new.patch"
				patch_file.write_text("--- /dev/null\n+++ b/new/item\n@@ -0,0 +1 @@\n+patch\n")
				mkdir, put = os.mkdir, []

				def late(path, *a, **k):
					if str(path) == str(target) and not put:
						put.append(case)
						if case in ("folder", "empty"):
							mine.rename(target)
						else:
							target.symlink_to(mine, target_is_directory=True)
					return mkdir(path, *a, **k)
				with patch.object(os, "mkdir", late):
					code, out = self.install(patch_file)
				self.assertEqual((put, code), ([case], 1), out)
				self.assertEqual([(p.name, p.read_text()) for p in target.iterdir()], [(theirs, "user")], out)

	def test_what_another_writer_put_there_meanwhile_stays(self):
		"""Another folder with a file of the same bytes and mode takes the place of a written one before the next write fails."""
		def meanwhile():
			(self.d / "other").mkdir()
			shutil.copy2(self.t / "sub" / "x", self.d / "other" / "x")
			(self.t / "sub").rename(self.d / "saved")
			(self.d / "other").rename(self.t / "sub")
		out = self.fail_third(meanwhile)
		self.assertEqual((self.t / "sub" / "x").read_text(), "sub/x1\n", out)


class Names(Base):
	def setUp(self):
		super().setUp()
		self.kit = self.d / "kit"
		self.kit.mkdir()
		self.cfg = self.kit / "session-master.json"

	def test_broken_settings_are_not_edited(self):
		text = '{"projects": {"first": {"name": "First"}}, "x": }'
		self.cfg.write_text(text)
		with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(names.KitError):
			names.add(str(self.d), str(self.kit), "Second")
		self.assertEqual(self.cfg.read_text(), text)

	def test_add_holds_the_lock_from_read_to_write(self):
		"""A second add waits, so that both entries stay."""
		self.cfg.write_text("{}")
		sf, held = PC.state_files(), []
		load, write = names.config_mod.json5_load, sf.write_file

		def locked():
			try:
				with side_files.lock(str(self.cfg), 0):
					held.append(False)
			except OSError:
				held.append(True)

		def reading(*a, **k):
			locked()
			return load(*a, **k)

		def writing(path, *a, **k):
			if str(path) == str(self.cfg):
				locked()
			write(path, *a, **k)
		with patch.object(sf, "write_file", writing), patch.object(names.config_mod, "json5_load", reading):
			names.add(str(self.d), str(self.kit), "Outer")
		self.assertTrue(len(held) >= 2 and all(held), held)	# every read and the write


if __name__ == "__main__":
	unittest.main()
