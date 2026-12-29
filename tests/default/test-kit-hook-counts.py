"""Line counts of a patch, the unchanged-file test of the reread guard and the process lookup of the file lock."""
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)


class Hooks(unittest.TestCase):
	"""A home with a copy of the kit."""

	@classmethod
	def setUpClass(cls):
		"""Load the copy in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		cls.kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		(cls.kit / "session-master-config.json").write_text(json.dumps({}), encoding="utf-8")
		env = mock.patch.dict(os.environ, dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off"), clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("counts_hook_master", cls.kit / "master.py")

	def test_patch_section_of_the_file(self):
		"""Each file of a patch gets its own counts, also with the same base name or a name which ends another one."""
		sections = ("*** Update File: x.py\n+a\n", "*** Update File: nested/x.py\n+a\n+b\n", "*** Update File: ax.py\n+a\n+b\n+c\n")
		for order in (sections, sections[::-1]):
			patch = "".join(order)
			for path, plus in (("x.py", 1), ("nested/x.py", 2), ("ax.py", 3), ("/r/x.py", 1), ("/r/nested/x.py", 2), ("/r/ax.py", 3)):
				self.assertEqual(self.m._patch_counts(patch, path), (plus, 0), path)

	def test_reread_of_a_file_changed_within_a_second(self):
		"""A second change in the same second restarts the count."""
		guard = tkit.load_path("counts_reread", self.kit / "reread-guard-hook.py")
		path = self.home / "note.md"
		event = json.dumps({"session_id": "s", "tool_name": "Read", "tool_input": {"file_path": str(path)}})

		def read(text, when):
			path.write_text(text, encoding="utf-8")
			os.utime(path, ns=(when, when))
			with mock.patch.object(sys, "stdin", io.StringIO(event)), mock.patch.object(sys, "stdout", io.StringIO()):
				guard.main()
			state = Path(guard.STATE, "reread-guard.json")
			return json.loads(state.read_text(encoding="utf-8"))["s"][str(path)]["count"]

		second = 1_700_000_000 * 10 ** 9
		self.assertEqual(read("aaaa", second), 1)
		self.assertEqual(read("aaaa", second), 2)
		self.assertEqual(read("bbbb", second + 10 ** 8), 1)

	def test_unclaimed_file_needs_no_process_lookup(self):
		"""The process tree is walked only for a file which somebody claimed."""
		processes = sys.modules["smk.session.processes"]
		data = dict(tool_name="Edit", tool_input={"file_path": str(self.home / "docs" / "a.md")}, cwd=str(self.home))
		with mock.patch.object(processes, "session_pid", wraps=processes.session_pid) as lookup:
			self.assertIsNone(self.m._hook_builtin_reason(data))
		self.assertEqual(lookup.call_count, 0)


if __name__ == "__main__":
	unittest.main()
