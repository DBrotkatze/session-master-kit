#!/usr/bin/env python3
"""Faults of the dashboard and its server: foreign queued writes, save receipts, output limits, panels and database discovery.
Every server, process and failure is simulated; a temporary project holds all files. Usage: python3 -I test-kit-review-dashboard.py"""
import atexit, contextlib, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, unittest
from types import SimpleNamespace
from unittest import mock
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrevd-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
M = tkit.load("master")
from smk.dashboard import (actions_add, api_actions, api_core, api_panels, metrics_sqlite, questions, receipts, server,  # noqa: E402
                           server_v3, shared)
from smk.base import platform_compat as PC  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.session import home  # noqa: E402
os.makedirs(home.STATE, exist_ok=True)


def fake(**master):
	"""The dashboard's shared module with a state folder of its own."""
	state = tempfile.mkdtemp(dir=TMP)
	values = dict(dict(STATE=state, PROJECT=TMP, PROJECTS=None, CONFIG={}), **master)
	return SimpleNamespace(M=SimpleNamespace(**values), P=home.P, PC=PC, KIT_DIR=home.KIT_DIR, TP=None)


class Waiting(unittest.TestCase):
	"""Requests written while the server was down."""

	def take_in(self, *requests):
		"""Take in the requests and return (commands run, posts, waiting folder)."""
		posts, ran = [], []
		box = fake(post=lambda sender, text, **kw: posts.append(text))
		folder = os.path.join(box.M.STATE, "server-waiting")
		os.makedirs(os.path.join(folder, "done"))
		for i, request in enumerate(requests):
			tkit.write(os.path.join(folder, "%02d.json" % i), json.dumps(request))
		with mock.patch.object(server_v3, "shared", box), mock.patch.object(server_v3, "saved_in_ledger", return_value=False), \
		     mock.patch.object(server_v3, "_run_child", lambda argv, *a: ran.append(argv) or (0, "", "")):
			server_v3._take_in(folder, sorted(n for n in os.listdir(folder) if n.endswith(".json")))
		return ran, posts, folder

	def request(self, rid, root):
		return {"id": rid * 32, "argv": ["t-add", rid], "cwd": root, "env": {"SESSION_MASTER_PROJECT_DIR": root}}

	def test_request_of_another_project_is_not_run(self):
		ran, posts, folder = self.take_in(self.request("a", os.path.join(TMP, "other")), self.request("b", TMP))
		self.assertEqual(ran, [["t-add", "b"]])
		self.assertIn("another project", posts[0])
		self.assertEqual(sorted(os.listdir(os.path.join(folder, "done"))), ["00.json", "01.json"])

	def test_malformed_record_does_not_stop_the_intake(self):
		ran, posts, _ = self.take_in([], self.request("b", TMP))
		self.assertEqual((ran, len(posts)), ([["t-add", "b"]], 1))


class Output(unittest.TestCase):
	"""Output of a forwarded command."""

	def test_long_output_is_drained(self):
		box = fake()
		kit = tempfile.mkdtemp(dir=TMP)
		box.KIT_DIR = kit
		tkit.write(os.path.join(kit, "master.py"), "import sys\nsys.stdout.write('x' * 300000)\n")
		with mock.patch.object(server_v3, "shared", box), mock.patch.object(server_v3, "_OUT_CAP", 1000):
			rc, out, err = server_v3._run_child([], TMP, dict(os.environ), timeout=20)
		self.assertEqual((rc, len(out)), (0, 1000))
		self.assertIn("cut", err)


class Receipts(unittest.TestCase):
	"""Answers of the page's saves by request id."""

	def test_two_listeners_keep_both_records(self):
		box = fake()
		with mock.patch.object(receipts, "shared", box):
			receipts.begin("a" * 16, "x")
			path = receipts._path()
			with open(path, encoding="utf-8") as f:
				rows = json.load(f)
			rows["b" * 16] = [rows["a" * 16][0], "y", 201, "{}"]	# saved by the other listener
			tkit.write(path, json.dumps(rows))
			receipts.done("a" * 16, 200, {})
			self.assertEqual(receipts.begin("b" * 16, "y"), (201, {}))

	def test_save_is_refused_when_its_id_cannot_be_recorded(self):
		with mock.patch.object(receipts, "shared", fake()):
			with mock.patch.object(home.P, "replace_retry", side_effect=OSError("full")), self.assertRaises(api_core.ApiError) as caught:
				receipts.begin("c" * 16, "x")
			self.assertEqual(caught.exception.code, "busy")
			self.assertIsNone(receipts.begin("c" * 16, "x"))


class Saves(unittest.TestCase):
	"""A task add with an unknown outcome."""

	def test_timeout_is_an_unknown_outcome(self):
		box = fake()
		box.ledger = mock.Mock(T_CATEGORIES=())
		with mock.patch.object(actions_add.subprocess, "run", side_effect=subprocess.TimeoutExpired("t-add", 20)), \
		     mock.patch.object(actions_add.actions_core, "_master_env", return_value=({}, None)), \
		     mock.patch.object(actions_add, "shared", box), self.assertRaises(api_core.ApiError) as caught:
			api_actions.post_task({}, {"title": "t"})
		self.assertEqual((caught.exception.status, caught.exception.code), (503, "outcome_unknown"))


class Restore(unittest.TestCase):
	"""The bind of a restart whose port is taken."""

	def test_restoring_gives_up(self):
		clock = [0.0]

		def tick(_):
			clock[0] += 5
			if clock[0] > 1000:
				raise AssertionError("retries without end")

		with mock.patch.object(server, "_DashboardServer", side_effect=OSError("in use")), mock.patch.object(server.time, "sleep", tick), \
		     mock.patch.object(server.time, "time", lambda: clock[0]), mock.patch.object(server.time, "monotonic", lambda: clock[0]), \
		     mock.patch.object(server, "_port_holder", return_value=""), self.assertRaises(server.KitError):
			server._bind_server(None, 8765, None, restoring=True)


class Panels(unittest.TestCase):
	"""Panels of one project, failed collections, database discovery."""

	def test_chats_of_other_projects_are_left_out(self):
		rows = [dict(source="chat", kind="chat", name=n, project_id=n, devices=[]) for n in ("home", "other")]
		with mock.patch.object(api_panels, "_chat_rows", return_value=rows):
			shown = api_panels._panel_processes({"_project_id": "home", "procs": []}, [])["rows"]
		self.assertEqual([r["name"] for r in shown], ["home"])

	def test_failed_question_collection_is_an_error(self):
		ledger = mock.Mock()
		ledger.question_snapshot.side_effect = KitError("damaged")
		box = fake()
		box.ledger = ledger
		with mock.patch.object(questions, "shared", box), self.assertRaises(KitError):
			questions._collect_questions_detail()

	@unittest.skipIf(os.name == "nt", "POSIX record locks")
	def test_discovery_keeps_the_lock_of_a_writer(self):
		path = os.path.join(TMP, "locks.sqlite")
		child = "import sqlite3,sys\ncon=sqlite3.connect(sys.argv[1],timeout=0,isolation_level=None)\ncon.execute('BEGIN IMMEDIATE')\n"
		con = sqlite3.connect(path, isolation_level=None)
		try:
			con.execute("CREATE TABLE t(x)")
			con.execute("BEGIN IMMEDIATE")
			con.execute("INSERT INTO t VALUES (1)")
			self.assertTrue(metrics_sqlite._is_database(path))
			self.assertNotEqual(subprocess.run([sys.executable, "-I", "-c", child, path], capture_output=True).returncode, 0)
		finally:
			con.close()
		tkit.write(os.path.join(TMP, "no.sqlite"), "plain text that is long enough to have a header")
		self.assertFalse(metrics_sqlite._is_database(os.path.join(TMP, "no.sqlite")))


if __name__ == "__main__":
	unittest.main()
