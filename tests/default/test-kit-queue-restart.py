#!/usr/bin/env python3
"""The end of the program which hosted the master: agent jobs lost to a signal are put back once, a master of the same name keeps
its free jobs free, and a detached
launcher ignores SIGHUP (the live service: tests/integration/check_host_end.py).
Usage: python3 -I tests/default/test-kit-queue-restart.py [KIT_ROOT]"""
import json
import os
import signal
import subprocess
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
store, plan = Q.store, Q.plan
from smk.agents import listening, workdirs  # noqa: E402
from smk.jobqueue import agent_job, service, starts  # noqa: E402
from smk.session import home, inbox, master_lock, processes, running  # noqa: E402

NOW = time.time()
HERE = tkit.temp_dir("queue-agents-")
FREE = {"load": 1.0, "mem_pct": 80.0, "mem_total_gb": 48.0, "disk_gb": 100.0, "agents": 0, "last_start": 0, "running_since": [], "quiet": False, "max_agents": 0}
os.makedirs(home.STATE, exist_ok=True)
os.makedirs(os.path.join(HERE, "bin"))
with open(os.path.join(HERE, "bin", "claude"), "w") as f:	# a provider that is not installed starts nothing
	f.write("#!/bin/sh\nexit 1\n")
os.chmod(f.name, 0o755)
os.environ["PATH"] = os.path.dirname(f.name) + os.pathsep + os.environ["PATH"]


def file(name, text=""):
	path = os.path.join(HERE, name)
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)
	return path


def start_of(pid):
	return processes.proc_row(pid)["start"]


def lock(fence=5, pid=None):
	pid = pid or os.getpid()
	with open(master_lock.LOCK, "w") as f:
		json.dump({"pid": pid, "lstart": start_of(pid) if pid == os.getpid() else "Mon Jan  1 00:00:00 2001", "fence_token": fence, "provider": "claude", "name": "m"}, f)


def registry(*rows):
	with open(running.PROCS, "w") as f:
		json.dump(list(rows), f)
	starts.agent_asks._procs[0] = None


def ran(job, status="STATUS: DONE", report="QUESTIONS: none", alive=False, rc=0, run="r1", added=None, **more):
	"""A registry entry of a run, with its status file and report."""
	work = os.path.join(HERE, "work", job)
	file("work/%s/report.md" % job, report + "\n")
	path = file("work/%s/status.md" % job, "2026-01-01 10:00 begun\n%s\n" % status)
	pid = {"worker_pid": os.getpid(), "worker_lstart": start_of(os.getpid())} if alive else \
		{"worker_pid": 99999999, "worker_lstart": "x", "worker_exit": True, "worker_rc": rc}
	stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 9999 if added is None else added))
	return dict({"kind": "agent", "agent": job, "run_id": run, "work_dir": work, "status": path, "added": stamp}, **dict(pid, **more))


def settings(launchers=None, runners=(), **agents):
	with open(os.environ["SMK_QUEUE_SETTINGS"], "w") as f:
		json.dump({"machine": {"runners": list(runners), "agents": dict({"enabled": True, "gap_seconds": 0, "launchers": launchers or {}}, **agents)}}, f)


BRIEF = file("brief.md", "Do it.\n")


def row(job="one", number=None, **start):
	r = agent_job._row("agent", job, 1, dict({"job": job, "brief": BRIEF, "sha": starts.sha_of(BRIEF), "providers": ["claude"], "fence": 5}, **start))
	return dict(r, id=number) if number else r


def put(*rows):
	return [agent_job._hand_in(r) for r in rows]


def look(room=FREE, provider=None, **more):
	why, blind = starts.room(dict(FREE, **room), store.agent_settings(), NOW)
	return dict({"lock": starts.live_lock(), "hold": starts.held_all(), "room": why, "blind": blind, "listens": True,
	             "provider": lambda name, kind: (provider or {}).get(name)}, **more)


def decided(values=None, now=NOW, **kw):
	state = store.load()
	facts = starts.Facts(state, now)
	facts._values = values or {}
	return starts.decide(state, facts, store.agent_settings(), look(**kw))


class Env(fx.Env):
	def __enter__(self):
		super().__enter__()
		settings()
		lock()
		registry()
		for name in ("INBOX", "OFFSET"):
			path = getattr(master_lock, name, None)
			if path and os.path.exists(path):
				os.remove(path)
		return self


no_disk_stop = mock.patch.object(starts.disk_guard, "agent_start", lambda *a: None)
no_disk_stop.start()


def master(name, fence, alive=True):
	lock(fence, None if alive else 99999999)
	with open(master_lock.LOCK) as f:
		data = json.load(f)
	with open(master_lock.LOCK, "w") as f:
		json.dump(dict(data, name=name), f)


def fences():
	return {j["id"]: j["start"]["fence"] for j in store.load()["jobs"]}


# ---- a run ended from outside ----
def ended(entries, code, n, gone=False, cancel=False):
	def begun(s):
		j = store.job(s, n)
		j.update(state="running", run="q", cancel=cancel, ended_ts=None)
		j["start"]["begun"] = {"run": "q", "at": NOW - 5, "pid": 99999999, "start": "x", "run_id": "r1"}
		s["outbox"] = []
	store.update(begun)
	registry(*entries)
	with mock.patch.object(starts, "listens", lambda lock: True):
		agent_job.settle(n, "q", gone, None if gone else code, 0, store.settings()[1])
	return store.job(store.load(), n)


killed = lambda **kw: ran("one", "working", rc=143, added=NOW, **kw)
for name, entries, code, gone in (("SIGTERM", [killed()], 143, False), ("SIGKILL of the launcher", [], 137, False), ("no result", [killed()], 0, True),
                             ("vanished without an exit code", [ran("one", "working", added=NOW, worker_exit=False, worker_rc=None)], 0, True)):
	with Env(Q):
		n = put(row("one"))[0]
		j = ended(entries, code, n, gone)
		ok(j["state"] == "waiting" and j["start"]["begun"] is None and "put back once" in str(j["why"]) and len(store.load()["outbox"]) == 1,
		   "put back once, told: " + name, str((j["state"], j["why"])))
		ok(ended(entries, code, n, gone)["state"] == "failed", "the second time it fails: " + name, str(store.job(store.load(), n)["why"]))
for name, entry, code, cancel, state in (("its agent said FAILED", lambda: ran("one", "STATUS: FAILED x", rc=143, added=NOW), 143, False, "failed"),
                                         ("an ordinary failure", lambda: ran("one", "working", rc=1, added=NOW), 1, False, "failed"),
                                         ("cancelled", killed, 143, True, "cancelled")):
	with Env(Q):
		n = put(row("one"))[0]
		j = ended([entry()], code, n, cancel=cancel)
		ok(j["state"] == state, "not put back: " + name, str((j["state"], j["why"])))

with Env(Q):
	n = put(row("one"))[0]
	j = ended([], None, n, True)
	ok(j["state"] == "waiting" and "put back once" in str(j["why"]), "put back once: the launcher vanished before the agent was registered", str((j["state"], j["why"])))
ok(not starts.lost_to_signal({"start": {"begun": {"seen": "r1"}}}, None, "", True, None), "a seen run whose record is another's now is not put back")
for said in ("STOPPED", "CANCELLED", "PARTIAL", "BLOCKED", "HANDOFF", "DONE"):
	with Env(Q):
		n = put(row("one"))[0]
		j = ended([ran("one", "STATUS: %s by itself" % said, rc=143, added=NOW)], 143, n)
		ok(j["state"] != "waiting", "not put back: its agent said " + said, str((j["state"], j["why"])))

# ---- the hold after a new master ----
from smk.jobqueue import cli as queue_cli  # noqa: E402


def three(env):
	ids = put(row("one"), row("two"), row("three"), row("old"))

	def change(s):
		store.job(s, ids[1])["start"]["held"] = {"by": "hand", "why": "by hand"}
		store.job(s, ids[3])["start"]["fence"] = 2
		store.job(s, ids[2]).update(state="running")
	store.update(change)
	master("m", 5)
	ok(starts.seen_master(now=NOW) is None, "first sight: nothing before it")
	return ids


with Env(Q) as env:
	a, b, c, d = three(env)
	master("m", 7)
	held = starts.resume(NOW + 1700)
	ok(fences() == {a: 7, b: 5, c: 7, d: 2} and held == [d], "same name within 30 minutes: free and running stay free, the rest held", str((fences(), held)))
	line = queue_cli.claim_line(held)
	ok("master.py queue release %d" % d in line, "claim names the command", line)
	ok(starts.resume(NOW + 1701) == [d], "asked again: the same")

for name, who, later in (("another name", "x", 10), ("a longer gap", "m", 1900)):
	with Env(Q) as env:
		a, b, c, d = three(env)
		master(who, 7)
		held = starts.resume(NOW + later)
		ok(fences() == {a: 5, b: 5, c: 5, d: 2} and held == [a, d], "held as before: " + name, str((fences(), held)))
		with mock.patch.object(processes, "session_pid", lambda *x: os.getpid()):
			code, out = env.cli("release", *map(str, held))
		ok(code == 0 and fences() == {a: 7, b: 5, c: 5, d: 7}, "one command releases exactly them: " + name, out)

with Env(Q) as env:	# an elected session without a name leaves the record
	a, b, c, d = three(env)
	with open(master_lock.LOCK) as f:
		data = json.load(f)
	with open(master_lock.LOCK, "w") as f:
		json.dump(dict(data, name=None, fence_token=6), f)
	ok(starts.seen_master(now=NOW + 5) is None, "elected: no master yet")
	master("m", 7)
	starts.resume(NOW + 10)
	ok(fences()[a] == 7, "the claim after an election still finds its jobs free", str(fences()))

# ---- SIGHUP ----
from smk.session import detach  # noqa: E402
before = signal.getsignal(signal.SIGHUP)
os.environ["SMK_DETACHED"] = "one"
detach.take()
ok(signal.getsignal(signal.SIGHUP) == signal.SIG_IGN, "a detached launcher ignores SIGHUP")
signal.signal(signal.SIGHUP, before)
detach._state.update(detached=False, job=None)

sys.exit(1 if tkit.failures() else 0)
