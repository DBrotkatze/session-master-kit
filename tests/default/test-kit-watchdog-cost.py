"""The watchdog of the task loop: one process table for all quiet agents, no path comparison for folders a command does not name."""
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, tkit.KIT)
import master  # noqa: E402,F401
from smk.agents import overview  # noqa: E402

ADDED = "2020-01-01 00:00:00"


class WatchdogCost(unittest.TestCase):
	"""Agents with an old status file, and finished agents with work folders."""

	def setUp(self):
		"""A work folder."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.folder = os.path.realpath(folder.name)

	def test_one_process_table_for_all_quiet_agents(self):
		"""Three quiet agents: the table is read once."""
		status = os.path.join(self.folder, "s.md")
		with open(status, "w", encoding="utf-8") as f:
			f.write("start\n")
		os.utime(status, (time.time() - 7200,) * 2)
		agents = [{"kind": "agent", "agent": "quiet%d" % n, "added": ADDED, "status": "s%d.md" % n} for n in range(3)]
		with patch.object(overview.running, "read_procs", return_value=agents), patch.object(overview.registry, "agent_state", return_value="RUNNING"), \
		     patch.object(overview.status_files, "status_abspath", return_value=status), patch.object(overview.status_files, "recent_files", return_value=[]), \
		     patch.object(overview.processes, "command_rows", return_value=[]) as table:
			self.assertEqual(len(overview.agents_stalled(20)), 3)
		self.assertEqual(table.call_count, 1)

	def test_leftover_compares_only_named_folders(self):
		"""Of many finished folders only the one a command names is compared; it is reported."""
		agents = [{"kind": "agent", "agent": "a%d" % n, "work_dir": os.path.join(self.folder, "a%d" % n), "archived": True, "ended": ADDED}
		          for n in range(50)]
		rows = [{"pid": 10 ** 7, "ppid": 1, "start": "s", "age": 9, "cmd": "python3 %s/A7/run.py" % self.folder.upper()},
		        {"pid": 10 ** 7 + 1, "ppid": 1, "start": "s", "age": 9, "cmd": "sleep 5"}]
		if not overview.PC.path_key("A") == "a":
			rows[0]["cmd"] = "python3 %s/a7/run.py" % self.folder
		real = overview.PC.names_path
		with patch.object(overview.running, "read_procs", return_value=agents), patch.object(overview.processes, "command_rows", return_value=rows), \
		     patch.object(overview.PC, "names_path", side_effect=real) as compared, \
		     patch.object(overview.home, "STATE", self.folder):
			found = overview.leftover_programs()
		self.assertEqual([f[0] for f in found], ["a7"])
		self.assertEqual(compared.call_count, 1)

	def test_passes_over_the_registry_list_each_folder_once(self):
		"""The watchdog and the task loop's observation ask within one block of folder listings."""
		from smk.base import once
		plugin = tkit.load_path("task_progress_cost_test", os.path.join(os.path.dirname(tkit.KIT), "examples", "plugins", "task_progress.py"))
		kept = []

		def looked(*args, **kwargs):
			kept.append(once._FILES.get() is not None)
			return None

		agents = [{"kind": "agent", "agent": "a", "added": ADDED, "status": "s.md"}]
		with patch.object(overview.running, "read_procs", return_value=agents), patch.object(overview.registry, "agent_state", return_value="RUNNING"), \
		     patch.object(overview.status_files, "status_abspath", side_effect=looked), patch.object(overview.processes, "command_rows", return_value=[]):
			overview.agents_stalled(20)
		with patch.object(plugin, "_facts", side_effect=lambda *a, **k: looked() or {"active": False, "state": "DONE", "line": "STATUS: DONE"}):
			plugin._observe(agents, self.folder, None)
			plugin._completion_nudges(agents, self.folder, object(), time.time(), 0)
		self.assertEqual(kept, [True] * len(kept))
		self.assertGreaterEqual(len(kept), 3)


if __name__ == "__main__":
	unittest.main()
