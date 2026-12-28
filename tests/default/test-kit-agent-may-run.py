"""state.may_run: an entry it rules out never resolves to a RESERVED state, so the hooks may skip its status file."""
import itertools
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "session-master-kit"))
from smk.agents import state  # noqa: E402


class MayRun(unittest.TestCase):
	def test_skipped_entries_are_never_reserved(self):
		flags = {"archived": (None, True), "done": (None, True), "worker_pid": (None, 4242), "worker_exit": (None, True), "worker_rc": (None, 1),
		         "outcome": (None, "DONE", "RUNNING"), "launcher_pid": (None, 4243), "pid": (None, 4244)}
		lines = ["", "STATUS: WAITING lock", "STATUS: DONE", "STATUS: HANDOFF", "STATUS: RUNNING"]
		skipped = 0
		for values in itertools.product(*flags.values()):
			entry = dict({k: v for k, v in zip(flags, values) if v is not None}, kind="agent", worker_lstart="x")
			if state.may_run(entry):
				continue
			for line, proc in itertools.product(lines, ("alive", "dead", "unknown")):
				got = state.resolve(entry, ".", line=line, probe=lambda row, p=proc: p)
				self.assertNotIn(got["state"], state.RESERVED, (entry, line, proc))
				skipped += 1
		self.assertGreater(skipped, 1000)


if __name__ == "__main__":
	unittest.main()
