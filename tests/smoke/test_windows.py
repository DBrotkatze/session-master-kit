"""Windows byte-range locks: the immediate try. The wait in the system is timed: integration/check_windows_locks.py."""
import os
from pathlib import Path
import sys
import tempfile
import unittest


class Locks(unittest.TestCase):
	"""Exercise Windows locks without starting a second process."""

	def setUp(self):
		"""Load the lock functions of this kit."""
		sys.dont_write_bytecode = True
		kit = str(Path(__file__).resolve().parents[2] / "session-master-kit")
		sys.path.insert(0, kit)
		self.addCleanup(sys.path.remove, kit)
		from smk.base import platform_compat
		self.pc = platform_compat

	@unittest.skipUnless(os.name == "nt", "requires Windows byte-range locks")
	def test_windows_locks(self):
		"""A second handle can acquire the byte only after release."""
		pc = self.pc
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "x.lock")
			with open(path, "a+") as handle, open(path, "a+") as holder:
				self.assertTrue(pc.lock_try(holder))
				try:
					self.assertFalse(pc.lock_try(handle))
				finally:
					pc.lock_un(holder)
				self.assertTrue(pc.lock_try(handle))
				pc.lock_un(handle)
