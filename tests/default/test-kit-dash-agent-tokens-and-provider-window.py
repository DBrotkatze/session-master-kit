#!/usr/bin/env python3
"""Offline test: the provider 7d window of the quota."""

import atexit
import shutil
import datetime
import json
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="smk-dashfixb-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
for d in ("state", "home", "docs"):
	os.makedirs(os.path.join(TMP, d), exist_ok=True)
os.environ.update({
	"SESSION_MASTER_DIR": os.path.join(TMP, "state"), "CLAUDE_MASTER_DIR": os.path.join(TMP, "state"), "HOME": os.path.join(TMP, "home"),
	"MASTER_LEDGER_FILE": os.path.join(TMP, "docs", "ledger.jsonl"), "MASTER_TASKS_FILE": os.path.join(TMP, "docs", "open-tasks.md"),
	"MASTER_QUESTIONS_FILE": os.path.join(TMP, "docs", "open-questions.md"), "MASTER_NO_STATS": "1", "MASTER_NO_CAFFEINE": "1",
	"SESSION_MASTER_PROJECT_DIR": TMP,
})
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))


def _load(name, path):
	"""Import the kit module from its file and return it."""
	return tkit.load_path(name, os.path.join(ROOT, path))


DM = _load("dashfixb_dm", "session-master-kit/dashboard_metrics.py")
M = _load("dashfixb_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()
PQ = _load("dashfixb_pq", "session-master-kit/provider_quota.py")

NOW = time.time()


def test_provider_window_uses_row_start():
	"""A row that started 8 days ago but ended an hour ago is not in the provider 7d window (the usage windows use the start)."""
	old = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - 8 * 86400))
	row = {"file": "old.jsonl", "provider": "claude", "kind": "session", "start": old, "duration_s": 8 * 86400 - 3600, "fresh": 1000, "model": "claude-opus-5-5"}
	with open(os.path.join(TMP, "state", "session-stats.jsonl"), "w", encoding="utf-8") as f:
		f.write(json.dumps(row) + "\n")
	assert PQ._collect_local_stats_usage(os.path.join(TMP, "state"), {}, now=NOW)["claude"]["tokens_7d"] == 0


if __name__ == "__main__":
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as exc:
				failed += 1
				print("FAIL", name, repr(exc))
	sys.exit(1 if failed else 0)
