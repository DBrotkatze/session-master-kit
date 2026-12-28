"""Base: exclusive renames and copies, process trees with reused ids, inbox numbers after lost posts."""
import contextlib
import errno
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)
sys.path.pop(0)

sys.dont_write_bytecode = True
sys.path.insert(0, tkit.KIT)
from smk.base import platform_compat as PC
SF = PC.state_files()


class Review(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory(prefix="smk review ")
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)

	def test_case_rename_keeps_a_file_written_meanwhile(self):
		"""An editor saves just before the rename, just after it, or puts a new file of its own there: its text is under one of both names."""
		def save():
			names = [n for n in os.listdir(self.dir) if n.lower() == "draft"]
			(self.dir / names[0]).write_text("new")

		def replaced():
			(self.dir / "part").write_text("new")
			os.replace(self.dir / "part", self.dir / "Draft")
		for at, writer in (("before", save), ("after", save), ("before", replaced), ("after", replaced)):
			with self.subTest(at=at, writer=writer.__name__):
				for name in os.listdir(self.dir):
					os.remove(self.dir / name)
				(self.dir / "Draft").write_text("old")
				calls = []

				def system(src, dst, *more, rename=PC._rename_new, **k):
					calls.append((os.path.basename(src), os.path.basename(dst)))
					if at == "before":
						writer()
					rename(src, dst, *more, **k)
					if at == "after":
						writer()
				with patch.object(PC, "_rename_new", system), patch.object(PC, "_take_free_name", system, create=True):
					try:
						PC.rename_case(str(self.dir), "Draft", "draft")
					except OSError:	# a file system which cannot do it says so
						pass
				self.assertEqual(calls, [("Draft", "draft")], "one rename, no other name on the way")
				self.assertIn("new", [p.read_text() for p in self.dir.iterdir()])
				self.assertEqual({p.name.lower() for p in self.dir.iterdir()}, {"draft"}, "nothing else is left")

	def test_case_rename_where_the_system_cannot(self):
		"""Both names are one entry: a refused rename says what to do; without a never-replacing rename macOS uses the plain one."""
		source, target = str(self.dir / "Draft"), str(self.dir / "draft")
		(self.dir / "Draft").write_text("old")
		for number in (errno.EEXIST, errno.ENOTSUP, errno.EACCES):
			for system in ("darwin", "linux"):
				with self.subTest(number=number, system=system), patch.object(PC, "PLATFORM", system), \
				     patch.object(PC, "_rename_new", side_effect=OSError(number, "planted")), patch.object(PC.os, "rename") as plain, \
				     patch.object(PC.os.path, "samestat", return_value=True), patch.object(PC.os, "lstat", return_value=None):
					if (number, system) == (errno.ENOTSUP, "darwin"):
						PC.rename_case(str(self.dir), "Draft", "draft")
						plain.assert_called_once_with(source, target)
						continue
					with self.assertRaisesRegex(OSError, "rename it by hand" if number == errno.EEXIST else "planted"):
						PC.rename_case(str(self.dir), "Draft", "draft")
					plain.assert_not_called()
		with patch.object(PC, "PLATFORM", "darwin"), patch.object(PC, "_rename_new", side_effect=OSError(errno.ENOTSUP, "planted")), \
		     patch.object(PC.os, "rename") as plain, patch.object(PC.os.path, "samestat", return_value=False), \
		     patch.object(PC.os, "lstat", return_value=None), self.assertRaisesRegex(OSError, "planted"):
			PC.rename_case(str(self.dir), "Draft", "draft")	# two entries: a plain rename could replace the other one
		plain.assert_not_called()
		self.assertEqual((self.dir / "Draft").read_text(), "old")

	def test_case_rename_where_the_flag_is_unknown(self):
		(self.dir / "Draft").write_text("old")
		real = os.path.lexists
		with patch.object(PC, "_rename_new", side_effect=OSError(errno.EINVAL, "planted")), \
		     patch.object(PC.os.path, "lexists", lambda p: False if str(p).endswith("draft") else real(p)):
			PC.rename_case(str(self.dir), "Draft", "draft")
		self.assertEqual(os.listdir(self.dir), ["draft"])

		def taken(src, dst):
			Path(dst).write_text("theirs")
			raise OSError(errno.EINVAL, "planted")
		with patch.object(PC, "_rename_new", taken), self.assertRaisesRegex(OSError, "planted"):
			PC.rename_case(str(self.dir), "draft", "other")	# the name was taken meanwhile
		self.assertEqual([(self.dir / n).read_text() for n in ("draft", "other")], ["old", "theirs"])

	def test_rename_on_windows_waits_for_a_reader(self):
		busy = PermissionError("planted")
		for errors, tries in (([busy, busy, None], 3), ([busy] * 9, 6)):
			with patch.object(PC, "is_windows", return_value=True), patch.object(PC.time, "sleep"), \
			     patch.object(PC.os, "rename", side_effect=errors) as rename, \
			     self.assertRaises(PermissionError) if errors[-1] else contextlib.nullcontext():
				PC._rename_new("a", "b")
			self.assertEqual(rename.call_count, tries)

	def test_case_rename_of_a_file_and_a_folder(self):
		(self.dir / "Folder").mkdir()
		(self.dir / "Folder" / "A").write_text("x")
		PC.rename_case(str(self.dir), os.path.join("Folder", "A"), os.path.join("folder", "a"))
		self.assertEqual(os.listdir(self.dir), ["folder"])
		self.assertEqual(os.listdir(self.dir / "folder"), ["a"])

	def test_move_without_hard_links_writes_everything_or_keeps_the_source(self):
		"""A copy that cannot be written keeps the source and says that a part can be left; the next move does not take that part for its own."""
		source, target = self.dir / "source", self.dir / "target"
		source.write_bytes(b"abcdefgh")
		open_ = os.open

		def readonly(name, flags, *a):	# every write to it fails
			os.close(open_(name, flags, *a))
			return open_(name, os.O_RDONLY)
		with patch.object(os, "link", side_effect=OSError("unsupported")):
			with patch.object(os, "open", readonly), self.assertRaisesRegex(OSError, "the source stays"):
				PC.move_exclusive(source, target)
			self.assertFalse(PC.move_exclusive(source, target))
			self.assertEqual(source.read_bytes(), b"abcdefgh")
			target.unlink()
			self.assertTrue(PC.move_exclusive(source, target))
		self.assertEqual(target.read_bytes(), b"abcdefgh")
		self.assertFalse(source.exists())

	def test_process_table_with_a_parent_loop(self):
		reads = []
		class Row(dict):
			def __getitem__(row, key):
				reads.append(key)
				assert len(reads) < 100, "the walk does not end"
				return super().__getitem__(key)
		found = PC.descendant_rows([Row(pid=81, ppid=72), Row(pid=72, ppid=81)], {81})
		self.assertEqual([(depth, row.get("pid")) for depth, row in found], [(0, 81), (1, 72)])

	def test_inbox_numbers_after_a_lost_unread_post(self):
		path = str(self.dir / "inbox.jsonl")
		one, two = SF.append_inbox(path, dict(text="one")), SF.append_inbox(path, dict(text="two"))
		Path(path).write_bytes(Path(path).read_bytes().splitlines(keepends=True)[0])
		self.assertGreater(SF.append_inbox(path, dict(text="three")), two)
		self.assertIn("INBOX ALARM", Path(path).read_text())


if __name__ == "__main__":
	unittest.main()
