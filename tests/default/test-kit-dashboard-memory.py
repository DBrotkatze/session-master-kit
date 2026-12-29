#!/usr/bin/env python3
"""Memory of the dashboard: a new transcript is read a block at a time, and the statistics rows kept between requests are small,
grow by the appended lines only and give the same values as a plain read.
Usage: python3 test-kit-dashboard-memory.py KIT_PROJECT_ROOT"""
import gc
import json
import os
import sys
import tracemalloc
import types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ.setdefault("DASHFIX_PLUGINS", "")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

MB = 1 << 20
_D = []


def dash():
	"""The dashboard module of the fixture project, loaded once in this process."""
	if not _D:
		F.build()
		os.environ.update(F.ENV)
		sys.path.insert(0, F.KIT)
		_D.append(tkit.load_path("dash_memory_test", F.DASH))
	return _D[0]


def traced(work):
	"""(result of WORK, peak bytes while it ran, bytes still held afterwards)."""
	gc.collect()
	tracemalloc.start()
	try:
		result = work()
		gc.collect()
		held, peak = tracemalloc.get_traced_memory()
	finally:
		tracemalloc.stop()
	return result, peak, held


def usage_line(number):
	return json.dumps({"type": "assistant", "timestamp": "2026-01-01T10:00:00Z", "message": {
		"id": "m%d" % number, "model": "claude-test", "usage": {"input_tokens": number, "output_tokens": 1}}}) + "\n"


def test_new_transcript_is_not_held_whole():
	"""A 24 MB transcript, one line longer than a block and an unfinished last line: low peak, every finished request once."""
	dash()
	from smk.dashboard import metrics_usage_rows as rows
	path = os.path.join(F.TMP, "large.jsonl")
	other = json.dumps({"type": "user", "text": "x" * 4000}) + "\n"
	with open(path, "w", encoding="utf-8", newline="\n") as f:
		start = json.dumps({"type": "user", "text": ""}) + "\n"	# the first request lies across the end of the first block read
		f.write(start.replace('""', '"%s"' % ("x" * (rows._READ_BLOCK - len(start) - 50))))
		for number in range(100):
			f.write(usage_line(number) + other * 60)
		f.write(json.dumps({"type": "user", "text": "y" * (3 * MB)}) + "\n" + usage_line(100) + usage_line(101)[:30])
	found, peak, _ = traced(lambda: rows._claude_usage_rows(path, "claude"))
	assert [r[1] for r in found] == list(range(101)), len(found)
	assert peak < 24 * MB, peak
	with open(path, "a", encoding="utf-8", newline="\n") as f:
		f.write(usage_line(101)[30:])
	assert [r[1] for r in rows._claude_usage_rows(path, "claude")] == list(range(102))


def stats_row(number):
	targets = [{"tool": "Bash", "what": "command %d of row %d %s" % (i, number, "z" * 60), "cost_weight": i, "seconds": 0.5} for i in range(20)]
	return {"file": "s%d" % number, "kind": "session", "targets": targets, "biggest": targets[:5], "start_requests": [[number, 2, 3]] * 30,
	        "restarts": [], "fresh": number}


def test_kept_rows_are_not_copied_for_reading_only():
	"""A reader that asks for no copy gets the kept rows themselves; the default gives its own rows."""
	dash()
	from smk.base import reuse
	from smk.usage import reporting
	if reporting.M is None:
		reporting.M = types.SimpleNamespace(LEDGER=None)
	path = os.path.join(F.TMP, "shared.jsonl")
	with open(path, "w", encoding="utf-8", newline="\n") as f:
		f.write(json.dumps(stats_row(1)) + "\n")
	with reuse.on():
		kept = reuse.jsonl_rows(path)
		assert reporting.jsonl(path, copy=False)[0] is kept[0]
		assert reporting.jsonl(path)[0] is not kept[0]


def test_live_snapshot_holds_the_kept_rows():
	"""The live snapshot of the dashboard reads the statistics rows: it holds the kept ones, no copy of each."""
	dash()
	from smk.base import reuse
	from smk.dashboard import shared, snapshot_live
	path = os.path.join(shared.M.STATE, "session-stats.jsonl")
	assert os.path.realpath(path).startswith(os.path.realpath(F.TMP) + os.sep), path
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "a", encoding="utf-8", newline="\n") as f:
		f.write(json.dumps(stats_row(1)) + "\n")
	with reuse.on():
		rows = snapshot_live._with_proc_table(snapshot_live._collect_live)["_stats_rows"]
		kept = reuse.jsonl_rows(path)
		assert kept and len(rows) == len(kept) and all(a is b for a, b in zip(rows, kept))


def test_kept_stats_rows_are_small_and_complete():
	"""Many requests over 1,500 rows hold a fraction of the parsed rows; an append parses one line; values equal a plain read."""
	dash()
	from smk.base import reuse
	from smk.usage import reporting
	if reporting.M is None:
		reporting.M = types.SimpleNamespace(LEDGER=None)	# the master module is bound only in master.py
	path = os.path.join(F.TMP, "stats.jsonl")
	with open(path, "w", encoding="utf-8", newline="\n") as f:
		f.writelines(json.dumps(stats_row(n)) + "\n" for n in range(1500))
	plain, _, plain_held = traced(lambda: reporting.jsonl(path))

	def requests():
		for _ in range(5):
			reporting.jsonl(path)
	with reuse.on():
		_, _, held = traced(requests)
		assert held < plain_held / 3, (held, plain_held)
		kept = reporting.jsonl(path)
		assert [{k: reuse.field(row, k) for k in row} for row in kept] == plain
		with open(path, "a", encoding="utf-8", newline="\n") as f:
			f.write(json.dumps(stats_row(1500)) + "\n")
		parsed, real = [], reuse._packed
		reuse._packed = lambda raw: parsed.append(raw) or real(raw)
		try:
			assert len(reporting.jsonl(path)) == 1501 and len(parsed) == 1, len(parsed)
		finally:
			reuse._packed = real
		os.replace(path, path + ".old")
		with open(path, "w", encoding="utf-8", newline="\n") as f:
			f.write(json.dumps(stats_row(7)) + "\n")
		assert [row["file"] for row in reporting.jsonl(path)] == ["s7"]


if __name__ == "__main__":
	sys.exit(F.run_tests(globals()))
