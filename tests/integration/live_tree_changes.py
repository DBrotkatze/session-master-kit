"""Live scenarios for test-kit-index-changes.py: the change reports of this system on real files. Run via integration/run.py."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-index-changes")
sys.path.insert(0, str(base.ROOT / "session-master-kit"))
import master  # noqa: E402,F401  (sets up the kit's modules)
from smk.base import platform_compat as PC  # noqa: E402


@unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "no change reports on this system")
class TreeChanges(unittest.TestCase):
	def told(self, watch, seconds, enough=bool):
		"""True as soon as WATCH tells a change (one that is ENOUGH), False when it tells none for SECONDS."""
		end = time.monotonic() + seconds
		while True:
			if enough(watch.changed()):
				return True
			if time.monotonic() >= end:
				return False
			time.sleep(0.02)

	def test_changes(self):
		with tempfile.TemporaryDirectory() as tmp:
			root, out = Path(tmp, "p"), Path(tmp, "out")
			for folder in (root / "a", root / ".smk", out):
				folder.mkdir(parents=True)
			f, moved = root / "a" / "f", root / "in" / "f"
			f.write_text("1")
			(out / "f").write_text("1")
			time.sleep(1)
			watch = PC.tree_changes(str(root), (".smk",))
			self.addCleanup(watch.close)
			for name, change, want in (
				("nothing", lambda: None, False), ("same size", lambda: f.write_text("2"), True), ("does not count", lambda: (root / ".smk" / "x").write_text("x"), False),
				("outside", lambda: (out / "f").write_text("2"), False), ("moved in", lambda: os.rename(out, root / "in"), True),
				("in it", lambda: moved.write_text("3"), True), ("deleted", moved.unlink, True)):
				change()
				self.assertIs(self.told(watch, 5 if want else 1), want, name)
				for _ in range(50):	# one change can be told in several parts
					if not want or not self.told(watch, 0.3):
						break
				else:
					self.fail("%s: the watch goes on telling changes" % name)
			os.rename(root, tmp + "/moved")
			with self.assertRaises(OSError):
				self.told(watch, 10, lambda found: False)


if __name__ == "__main__":
	cases.run(TreeChanges)
