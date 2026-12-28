#!/usr/bin/env python3
"""`queue wait` in its own process (as on Windows) without reading the queue at each poll (stdlib only, run on POSIX): the note of the unfinished jobs beside
queue.json, a wait while other jobs change, a writer which leaves no note, the end of the job.
Usage: python3 -I tests/default/test-kit-queue-wait.py [KIT_ROOT]"""
import contextlib
import io
import json
import os
import sys
import time
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

if os.name == "nt":
	print("SKIP the job queue tests need POSIX")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
Q = fx.load(ROOT)
store, cli = Q.store, Q.cli


def waited(polls, at_poll):
	"""Add a job and wait for it; AT_POLL(poll number, job number) runs in place of each sleep. Return (code, reads of the queue)."""
	with fx.Env(Q) as env:
		with open(os.environ["SMK_QUEUE_SETTINGS"], "w") as f:
			json.dump({"machine": {"runners": [env.local("one")], "queue": {}}}, f)
		env.cli("add", "--", "true")
		number = store.load()["jobs"][-1]["id"]
		reads, seen, real = [], [0], store.load

		def load():
			reads.append(1)
			return real()

		def sleep(_):
			seen[0] += 1
			assert seen[0] < polls, "the wait does not end"
			with mock.patch.object(store, "load", real):
				at_poll(seen[0], number)
		with mock.patch.object(store, "load", load), mock.patch.object(cli.time, "sleep", sleep), \
				contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			code = cli._follow_here(number)
		return code, len(reads)


def end(number, state):
	store.finish(store.job(state, number), "done", code=0)


def others_change(poll, number):
	"""The queue is written at every poll, the job ends at the tenth."""
	def change(state):
		state["paused"] = bool(poll % 2)
		if poll == 10:
			end(number, state)
	store.update(change)


code, reads = waited(20, others_change)
ok(code == 0, "the wait ends with the job's exit code", str(code))
ok(reads == 1, "ten polls of a changing queue read it once, at the end", "%d reads" % reads)


def plain_writer(poll, number):
	"""A writer which leaves no note (an older kit): the waiter reads the file, once per change."""
	if poll in (2, 6):
		with open(store.path("queue.json"), encoding="utf-8") as f:
			state = json.load(f)
		state["paused"] = poll == 2
		if poll == 6:
			end(number, state)
		with open(store.path("queue.json") + ".new", "w", encoding="utf-8") as f:
			json.dump(state, f)
		os.replace(store.path("queue.json") + ".new", store.path("queue.json"))


code, reads = waited(20, plain_writer)
ok(code == 0 and reads == 2, "without a note each change is read once and the end is seen", "%s, %d reads" % (code, reads))


def cancelled(poll, number):
	if poll == 2:
		os.remove(store.path("queue.json") + ".live") if os.path.exists(store.path("queue.json") + ".live") else None
		store.update(lambda state: store.finish(store.job(state, number), "cancelled", why="x"))


code, reads = waited(20, cancelled)
ok(code == 130, "a cancelled job ends the wait", str(code))

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
