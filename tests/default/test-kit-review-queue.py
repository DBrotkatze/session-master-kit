#!/usr/bin/env python3
"""Queue cases with a wrong target or a lost record: a reused process id, a late result, a changed file with its old time, a short
output, another installation's rows and posts, a failed job, a clock step, a damaged queue file, a takeover. No service, no signals.
Usage: python3 -I test-kit-review-queue.py [KIT_ROOT]"""
import base64, io, contextlib, json, os, sys, time, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
Q = fx.load(str(ROOT))
S, V, PC = Q.store, Q.service, Q.store.PC
from smk.jobqueue import agent_job as AJ, starts  # noqa: E402


class Base(unittest.TestCase):
	def setUp(self):
		self.d = Path(tkit.temp_dir("kit queue review ")).resolve()
		env = patch.dict(os.environ, SMK_QUEUE_DIR=str(self.d / "queue"), SESSION_MASTER_STATE_ROOT=str(self.d / "root"))
		env.start()
		self.addCleanup(env.stop)


class Service(Base):
	def test_reused_pid_of_another_service_is_not_stopped(self):
		old = self.d / "old"
		old.mkdir()
		(old / "service.json").write_text(json.dumps(dict(pid=98765, start="old")))
		with patch.object(S, "lock_service", side_effect=[None, io.StringIO()]), patch.object(V.PC, "lock_un"), patch.object(V.PC, "terminate") as kill, \
				patch.object(V.PC, "lock_process_start", return_value="fresh"), patch.object(V.PC, "fresh_process_row", return_value={"cmd": "master.py queue serve"}):
			self.assertFalse(V.stop_old(str(old)))
		kill.assert_not_called()

	def link(self, size, data):
		link = V.Link.__new__(V.Link)

		def call(op, *a, **k):
			if op == "outs":
				return {"files": [["item", size, 0o644]]}
			return {"data": data[k["offset"]:]}
		link.call = call
		return link

	def test_short_output_replaces_nothing(self):
		(self.d / "item").write_text("previous")
		with self.assertRaises(ValueError):
			self.link(3, b"").download("run", ["item"], str(self.d))
		self.assertEqual((self.d / "item").read_text(), "previous")
		self.assertEqual(os.listdir(self.d), ["item"])

	def test_result_of_a_run_given_up_is_not_published(self):
		(self.d / "item").write_text("newer")
		self.link(5, b"stale").download("run", ["item"], str(self.d), publish=lambda move: None)
		self.assertEqual((self.d / "item").read_text(), "newer")
		self.assertEqual(os.listdir(self.d), ["item"])

	def test_follow_publishes_only_for_the_active_run(self):
		job = dict(id=1, run="run", state="running", offset=0, outs=["item"], out_to=str(self.d), cancel=False)
		link = self.link(5, b"stale")
		read = link.call
		link.call = lambda op, *a, **k: ({"runs": {"run": dict(state="done", offset=0, data="", result=dict(code=0, reason=None))}}
		                                 if op == "poll" else read(op, *a, **k))
		(self.d / "item").write_text("newer")
		machine = next(c for c in vars(V).values() if isinstance(c, type) and "follow" in vars(c)).__new__(
			next(c for c in vars(V).values() if isinstance(c, type) and "follow" in vars(c)))
		machine.link, machine.machine, machine.cfg = link, "m", {}
		machine.remove = lambda run: None
		given_up = {"jobs": [dict(job, run=None, state="waiting")]}
		with patch.object(S, "update", lambda change: change(given_up)):
			machine.follow(job)
		self.assertEqual((self.d / "item").read_text(), "newer")

	def test_change_with_restored_time_is_sent(self):
		tree = self.d / "tree"
		tree.mkdir()
		(tree / "item").write_text("abc")
		ts = (tree / "item").stat().st_mtime_ns
		link = V.Link.__new__(V.Link)
		link.call = lambda *a, **k: {"missing": []}
		first = link.upload(str(tree))[0]
		changed = (tree / "item").stat().st_ctime_ns
		(tree / "item").write_text("xyz")
		os.utime(tree / "item", ns=(ts, ts))
		while os.name != "nt" and (tree / "item").stat().st_ctime_ns == changed:	# a coarse file clock
			os.utime(tree / "item", ns=(ts, ts))
		if os.name != "nt":
			self.assertNotEqual(link.upload(str(tree))[0], first)


class Store(Base):
	def test_queue_with_a_wrong_job_list_is_not_emptied(self):
		S.update(lambda s: None)
		Path(S.path("queue.json")).write_text('{"jobs": {"1": {"id": 1}}, "next": 2}')
		with self.assertRaises(ValueError):
			S.update(lambda s: s.update(paused=True))
		self.assertIn('"1"', Path(S.path("queue.json")).read_text())

	def test_takeover_renumbers_job_conditions(self):
		base = dict(AJ._row("next", "t", None, {}), id=0)
		old = self.d / "old"
		old.mkdir()
		rows = [dict(base, id=1, state="done"), dict(base, id=3), dict(base, id=4, start=dict(base["start"], when=["job 3", "T5"]))]
		(old / "queue.json").write_text(json.dumps(dict(id="old", jobs=rows, next=5)))
		S.update(lambda s: s.update(next=2))
		S.take_over(str(old))
		jobs = S.load()["jobs"]
		self.assertEqual(jobs[1]["start"]["when"], ["job %d" % jobs[0]["id"], "T5"])

	def test_clock_step_does_not_expire_a_run(self):
		job = dict(state="running", started_ts=time.time() - 7200, started_mono=time.monotonic(), minutes=10, repeatable=False)
		self.assertTrue(S.bound(job, {"lost_after": 60}))


class Agents(Base):
	def rows(self, state_dir):
		return AJ._row("agent", "agent", 1, dict(job="j", fence=3))

	def test_release_leaves_another_installation(self):
		own, other = self.rows(None), self.rows(None)
		own.update(id=1)
		other.update(id=2, state_dir=str(self.d / "other"))
		state = {"jobs": [own, other]}
		with patch.object(S, "update", lambda change: change(state)), patch.object(AJ, "_master", return_value=dict(fence_token=4)), \
				patch.object(starts, "release_all"):
			AJ.release("all")
			self.assertEqual((own["start"]["fence"], other["start"]["fence"]), (4, 3))
			with patch.object(S, "load", return_value=state), self.assertRaises(ValueError):
				AJ.release("2")

	def test_post_waits_for_its_installation(self):
		state = {"jobs": []}
		AJ.tell(state, "message")
		with patch.object(starts.home, "STATE", str(self.d / "B")), patch.object(S, "load", return_value=state), \
				patch.object(S, "update", lambda change: change(state)), patch.object(starts, "live_lock", return_value={"pid": 42}), \
				patch.object(AJ.inbox, "post") as post:
			AJ.deliver()
		post.assert_not_called()
		self.assertEqual(len(state["outbox"]), 1)

	def test_failed_job_is_not_met_by_an_earlier_run(self):
		job, later = self.rows(None), self.rows(None)
		job.update(id=1, state="failed")
		later.update(id=2)
		facts = starts.Facts({"jobs": [job, later]})
		facts.entry = lambda j: dict(agent="j", run_id="previous", done=True, worker_exit=True, worker_rc=0)
		facts.posts = lambda: []
		with patch.object(starts.chain, "job_result", return_value=(True, "previous success")), patch.object(starts, "_archived", return_value=[]):
			self.assertNotEqual(starts.condition("job 1", later, facts)[0], "ok")

	def test_quoted_missing_path_stays_whole(self):
		gone = str(self.d / "does not exist.md")
		self.assertEqual(starts.named_files('Read "%s"' % gone, str(self.d / "w"), "j"), [gone])
		if os.path.isfile("/bin/ls"):
			self.assertEqual(starts.named_files("Run `/bin/ls -l`", str(self.d / "w"), "j"), ["/bin/ls"])


class Sample(Base):
	def test_held_places_are_named_to_the_metrics(self):
		rows = [dict(id=1, run="a", title="held", machine="m", state="running", argv=["env", "QUEUE_HOLD=1"]),
		        dict(id=2, run="b", title="work", machine="m", state="running", argv=["true"])]
		worker, seen = V.Worker.__new__(V.Worker), []
		worker.machine, worker.look, worker.runner, worker.waiting = "m", {"ok": True}, {}, []
		worker.link = type("L", (), {"open": lambda s: None, "call": lambda s, *a, **k: {"sample": {}}})()
		worker.feed = type("F", (), {"take": lambda s, row, context, now: seen.append(context) or []})()
		with patch.object(S, "load", return_value={"jobs": rows}):
			worker.sample({"tell": False})
		self.assertEqual(seen[0]["held"], ["a"])
		self.assertEqual([run for run, _ in seen[0]["running"]], ["a", "b"])


class Plan(Base):
	def test_background_job_waits_for_power(self):
		job = {"class": "background", "mem_gb": 0, "cpus": 1}
		m = {"_look": {"cgroup2": True, "power": False}, "_runner": {"needs_power": True}, "_held": [], "_background": [], "state": "busy",
		     "_kind": "place", "reason": "full", "_disk": None, "_mem": 8, "_mem_main": 8}
		self.assertEqual(Q.plan._no_room(job, m, {})[0], "power")


if __name__ == "__main__":
	unittest.main()
