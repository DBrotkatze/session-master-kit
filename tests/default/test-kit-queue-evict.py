#!/usr/bin/env python3
"""Which background run is ended when a machine is short of memory: never a held place, whose work runs outside the queue."""
import ast
import io
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper: its guard of the caller's state comes first)
del sys.path[0]

KIT =os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "session-master-kit")


def supervisor_function(name):
	"""The function NAME of the supervisor source which the queue sends to a machine."""
	with open(os.path.join(KIT, "smk", "jobqueue", "agent.py"), encoding="utf-8") as f:
		tree = ast.parse(f.read())
	source = next(n.value.value for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "SUPERVISOR")
	found = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == name)
	return compile(ast.Module(body=[found], type_ignores=[]), "supervisor", "exec")


def fake_open(path, *args, **kwargs):
	if path == "/proc/meminfo":
		return io.StringIO("MemAvailable: 524288 kB\n")	# 0.5 GB free
	if path == "/proc/pressure/memory":
		raise OSError(path)
	return open(path, *args, **kwargs)


def ended(jobs, name, hold):
	"""The reason the run NAME is ended for, None when it goes on."""
	space = {"os": os, "json": json, "open": fake_open, "run": os.path.join(jobs, name),
	         "background": {"min_free_gb": 2, "hold": hold}}
	exec(supervisor_function("short_of_memory"), space)
	return space["short_of_memory"]()


def add(jobs, name, stamp, hold):
	os.mkdir(os.path.join(jobs, name))
	path = os.path.join(jobs, name, "spec.json")
	with open(path, "w", encoding="utf-8") as f:
		json.dump({"background": {"hold": hold}}, f)
	os.utime(path, (stamp, stamp))


def main():
	jobs, failed = tempfile.mkdtemp(), []
	try:
		add(jobs, "work", 1000, False)
		add(jobs, "place", 2000, True)	# younger than the work
		if ended(jobs, "place", True) is not None:
			failed.append("a held place was ended for memory")
		if not (ended(jobs, "work", False) or "").startswith("evicted"):
			failed.append("a younger held place protected an older run")
		add(jobs, "later", 3000, False)
		if ended(jobs, "work", False) is not None:
			failed.append("an older run was ended before a younger one")
		add(jobs, "other-schema", 4000, False)
		with open(os.path.join(jobs, "other-schema", "spec.json"), "w", encoding="utf-8") as f:
			json.dump({"background": True}, f)
		os.utime(os.path.join(jobs, "other-schema", "spec.json"), (4000, 4000))
		if not (ended(jobs, "later", False) or "").startswith("evicted"):
			failed.append("a neighbour with another form of its record was taken for a younger run")
	finally:
		shutil.rmtree(jobs)
	for text in failed:
		print("FAIL: " + text)
	print("test-kit-queue-evict: %s" % ("FAILED" if failed else "ok"))
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
