#!/usr/bin/env python3
"""Install: the record belongs to the install that wrote the files, an unfinished install of an older kit stops kit-restore, and a copy that
stops leaves no temporary file. In this process, temporary folders only. Usage: python3 -I test-kit-install-faults.py [KIT_ROOT]"""
import contextlib
import io
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
TMP = os.path.realpath(tkit.temp_dir("kit-install-"))
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "root"), SESSION_MASTER_DIR=os.path.join(TMP, "state"), CLAUDE_MASTER_DIR=os.path.join(TMP, "state"),
                  CLAUDE_PROJECT_DIR=os.path.join(TMP, "home"))
os.makedirs(os.path.join(TMP, "home"))
tkit.load("master", folder=KIT)
from smk.base import flat  # noqa: E402
from smk.install import kit_files  # noqa: E402
installer = flat.submod("installer")


class Stop(BaseException):
	"""Ends an install at a chosen point."""


class Install(unittest.TestCase):
	"""One project folder per test."""

	def setUp(self):
		"""Make the project with an empty kit folder."""
		self.top = tkit.temp_dir("kit-install-")
		self.dest = os.path.join(self.top, "session-master-kit")
		os.makedirs(self.dest)

	def test_the_record_is_written_under_the_lock_of_the_install(self):
		"""Nobody else can start an install before the record and the originals are written."""
		marker = os.path.join(installer._KL.kit_state(self.dest), installer.M.INSTALL_MARKER)

		def record(dest, files):
			"""Try to take the lock, then end the install."""
			other = kit_files.lock_marker(marker)
			if other:
				other.close()
			self.assertIsNone(other)
			raise Stop()
		with patch.object(installer, "_install_checked", return_value=0), patch.object(kit_files, "record", record), \
		     contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Stop):
			installer.install_kit(self.top, report_hooks=False)

	def test_an_unfinished_install_of_an_older_kit_stops_a_restore(self):
		"""The marker of a kit before 15.1.0 counts as much as the present one."""
		tkit.write(os.path.join(self.dest, ".state", kit_files.PENDING), "upgrade")
		with patch.object(kit_files, "_restore", return_value=0) as restored, contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(kit_files.restore(self.dest, [], everything=True), 1)
			self.assertFalse(restored.called)
			self.assertIn("did not finish", out.getvalue())
			tkit.write(os.path.join(self.dest, ".state", kit_files.PENDING), "")
			self.assertEqual(kit_files.restore(self.dest, [], everything=True), 0)

	def test_a_copy_that_stops_leaves_no_temporary_file(self):
		"""The files prepared before the one that fails are removed."""
		source = os.path.join(self.top, "source")
		names = ["a.py", "b.py", "c.py"]
		for name in names:
			tkit.write(os.path.join(source, name), "new\n")
		tkit.write(os.path.join(self.dest, "a.py"), "old\n")
		stage, made = installer._stage, []

		def second_fails(path, data, mode=None):
			"""The disk is full at the second file."""
			if made:
				raise OSError("disk full")
			made.append(stage(path, data, mode))
			return made[0]
		master = SimpleNamespace(KIT_DIR=source, KIT_FOLDER="session-master-kit")
		with patch.object(installer, "M", master), patch.object(installer, "kit_payload", lambda *a: names), patch.object(installer, "_stage", second_fails), \
		     contextlib.redirect_stdout(io.StringIO()), self.assertRaises(OSError):
			installer._copy_kit(self.dest)
		self.assertFalse(os.path.exists(made[0]))
		self.assertEqual(tkit.read(os.path.join(self.dest, "a.py")), "old\n")


if __name__ == "__main__":
	unittest.main()
