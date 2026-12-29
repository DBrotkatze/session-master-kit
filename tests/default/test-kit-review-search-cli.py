#!/usr/bin/env python3
"""Faults of search and CLI: other programs' databases and files, stale folders, the helper lock and log, and commands that act on
the wrong items. A temporary project holds all files. Usage: python3 -I test-kit-review-search-cli.py"""
import atexit, contextlib, io, json, os, shutil, sqlite3, sys, tempfile, unittest, urllib.error
from contextlib import closing
from types import SimpleNamespace
from unittest import mock
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrev5-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "CODE_SEARCH_"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", SMK_SEARCH_NO_METRICS="1")
tkit.load("master")
from smk.base.errors import KitError  # noqa: E402
from smk.cli import agent_commands, checks, item_commands, table  # noqa: E402
from smk.search import data_index, doc_keywords as kw, doc_search as ds, helper_llm as H, moved, vector_share as vs  # noqa: E402


def write(file, text):
	"""Write TEXT to FILE, creating its folder."""
	os.makedirs(os.path.dirname(file), exist_ok=True)
	with open(file, "w", encoding="utf-8") as f:
		f.write(text)


def read(file):
	with open(file, "rb") as f:
		return f.read()


class Projects:
	"""A registry with one project folder."""
	def __init__(self, folder):
		self.rows = {"home": {"folder": folder, "name": "home"}}

	def current(self):
		return "home"

	def folder(self, key):
		return self.rows[key]["folder"]


class Base(unittest.TestCase):
	def setUp(self):
		self.top = tempfile.mkdtemp(dir=TMP)

	def patch(self, obj, name, value):
		p = mock.patch.object(obj, name, value)
		p.start()
		self.addCleanup(p.stop)


class Docs(Base):
	def setUp(self):
		super().setUp()
		self.root, self.db = os.path.join(self.top, "proj [v2]"), os.path.join(self.top, "docs.sqlite")
		write(os.path.join(self.root, "docs", "guide.md"), "# Guide\n\nalpha text\n")
		for name, value in (("PROJECTS", None), ("COPY", None), ("PROJECT", self.root), ("db_path", lambda project=False: self.db)):
			self.patch(ds, name, value)

	def index(self):
		with mock.patch.object(ds, "find_project", lambda: self.root):
			ds.cmd_index(SimpleNamespace(root=self.root, glob=["docs/*.md"]), quiet=True)

	def rows(self, sql="select path from files"):
		with closing(sqlite3.connect(self.db)) as c:
			return [r[0] for r in c.execute(sql)]

	def test_a_foreign_database_keeps_its_rows(self):
		with closing(sqlite3.connect(self.db)) as c:
			c.execute("create table files(path text primary key, mtime real, size int)")
			c.execute("insert into files values('invoice', 1, 2)")
			c.commit()
		before = read(self.db)
		with self.assertRaises(KitError):
			self.index()
		self.assertEqual(read(self.db), before)

	def test_the_kits_database_is_opened_again(self):
		self.index()
		self.index()
		self.assertEqual(self.rows(), ["docs/guide.md"])

	def test_brackets_in_the_folder_name_stay_literal(self):
		write(os.path.join(self.top, "proj v", "docs", "guide.md"), "# Guide\n\nbravo\n")
		self.assertEqual(ds.find_files(self.root, ["docs/*.md"]), ["docs/guide.md"])

	def test_brackets_in_the_folder_name_stay_literal_for_sources(self):
		write(os.path.join(self.root, "src", "a.py"), "x = 1\n")
		write(os.path.join(self.top, "proj v", "src", "b.py"), "x = 2\n")
		pc = SimpleNamespace(walk_needs_junction_check=lambda: False)
		with mock.patch.dict(sys.modules, {"smk_platform_compat": pc}):
			found = list(data_index.walk_sources(self.root, ["src"], ({".py"}, set(), []), set(), []))
		self.assertEqual(len(found), 1, found)

	def test_a_search_refuses_and_keeps_one_snapshot(self):
		self.index()
		self.patch(ds, "PROJECTS", Projects(self.root))
		self.patch(ds, "_rebuild_moved", lambda *a: False)
		args = SimpleNamespace(cmd="q", no_index=True)
		with closing(ds.ready(args)) as c:
			with closing(sqlite3.connect(self.db)) as other:
				other.execute("update chunks set text='bravo'")
				other.commit()
			self.assertNotIn("bravo", c.execute("select text from chunks").fetchone()[0])
		with closing(sqlite3.connect(self.db)) as other:  # rebuilt for another folder after the check
			other.execute("update meta set v=? where k='root'", (self.top,))
			other.commit()
		with self.assertRaises(KitError):
			ds.ready(args).close()


class Files(Base):
	def test_a_rebuild_keeps_a_file_named_like_its_staging_database(self):
		db = os.path.join(self.top, "docs.sqlite")
		write(db + ".new", "draft")

		def build(new):
			raise OSError("injected")
		with self.assertRaises(OSError):
			moved._replace(db, "before", build)
		self.assertEqual(read(db + ".new"), b"draft")
		self.assertEqual([n for n in os.listdir(self.top) if not n.endswith(".lock")], ["docs.sqlite.new"])

	def export(self, target, meanwhile):
		def collect(*a, **k):
			meanwhile()
			return {("m@d", 1): [b"k" * 21]}
		self.patch(vs, "_settings", lambda *a: (self.top, {"helper": self.top, "doc": "", "code": ""}))
		self.patch(vs, "_project_texts", lambda *a: (["t"], 0))
		self.patch(vs, "_stored", collect)
		self.patch(vs.os.path, "isfile", lambda p: True)
		return vs.export(target, "home", project=self.top, config={}, state=self.top, rag=self.top)

	def test_export_keeps_a_file_written_meanwhile(self):
		for name, first in (("absent", None), ("export", vs.MAGIC + b"old")):
			target = os.path.join(self.top, name)
			if first:
				with open(target, "wb") as f:
					f.write(first)

			def other():
				write(target + ".o", "someone else's")
				os.replace(target + ".o", target)
			with self.subTest(name), self.assertRaises(KitError):
				self.export(target, other)
			self.assertEqual(read(target), b"someone else's")


class Keywords(Base):
	def test_an_unreadable_document_keeps_its_task_and_fails_the_check(self):
		doc = os.path.join(self.top, "docs", "a.md")
		write(doc, "# A\n\ntext\n")
		record = SimpleNamespace(registry=None)
		self.patch(kw, "projects", lambda r: {"home": (self.top, os.path.dirname(doc))})
		self.patch(kw, "settings", lambda r: {"check": True, "interval_hours": 0, "exclude": []})
		calls = []
		self.patch(kw, "_task", lambda led, key, name, bad, stale=False: calls.append(list(bad)) or 1)
		kw.loop_step(record, self.top, None, lambda *a: None, now=1000000)

		def denied(path):
			raise PermissionError(13, "denied", path)
		self.patch(kw, "problem", denied)
		for now, stamp in ((2000000, [1, 1]), (3000000, [2, 2])):
			self.patch(kw, "_stamp", lambda path, s=stamp: s)
			kw.loop_step(record, self.top, None, lambda *a: None, now=now)
			self.assertEqual([rel for rel, _ in calls[-1]], ["docs/a.md"])
		os.unlink(os.path.join(self.top, kw.STATE_FILE))  # never read before: nothing to close either
		del calls[:]
		kw.loop_step(record, self.top, None, lambda *a: None, now=4000000)
		self.assertEqual(calls, [])
		with contextlib.redirect_stderr(io.StringIO()):
			self.assertEqual(kw.cli(["--check", doc], record, self.top), 1)


class Helper(Base):
	def test_index_texts_skip_an_index_of_another_folder(self):
		db = os.path.join(self.top, "docs.sqlite")
		with closing(sqlite3.connect(db)) as c:
			c.execute("create table meta(k text primary key, v text)")
			c.execute("insert into meta values('root', ?)", (os.path.join(self.top, "former"),))
			c.execute("create table chunks(path, l1, heading, text)")
			c.execute("insert into chunks values('a', 1, 'h', 'old text')")
			c.commit()
		registry = SimpleNamespace(project_registry=lambda kit: Projects(self.top))
		self.patch(H, "_providers", lambda: registry)
		self.patch(H.paths, "indexes", lambda *a: {"doc": db, "code": db})
		for docs, code in ((True, False), (False, True)):
			with self.subTest(docs=docs), self.assertRaises(KitError):
				H._index_texts(self.top, {"projects": {"a": 1}}, self.top, docs, code, 0)

	def test_one_of_two_contenders_takes_a_stale_lock(self):
		write(os.path.join(self.top, H.LOCK_FILE), json.dumps({"pid": os.getpid(), "ts": 0, "max_age": 1}))
		got, real = [], PCm.replace_atomic

		def replace(src, dst):
			if not got:  # one contender acts between the first one's check and its rename, one right after the rename
				got.append(None)
				got[0] = H.try_lock(self.top, 60)
				real(src, dst)
				got.append(H.try_lock(self.top, 60))
				return
			real(src, dst)
		self.patch(PCm, "replace_atomic", replace)
		got_first = H.try_lock(self.top, 60)
		self.assertEqual(len(got), 2, "nobody acted in between")
		self.assertEqual(len([t for t in (got_first, *got) if t]), 1)

	def test_an_http_error_keeps_no_server_text(self):
		def fail(*a, **k):
			raise urllib.error.HTTPError("u", 404, "no", {}, io.BytesIO(b'{"error": "echo_sample"}'))
		with mock.patch("urllib.request.urlopen", fail), self.assertRaises(H.HelperError) as cm:
			H._http("POST", "/api/chat", {"url": "http://127.0.0.1:1", "base_url": "http://127.0.0.1:1", "host": ""}, {}, timeout=1)
		self.assertNotIn("echo_sample", str(cm.exception))
		self.assertTrue(str(cm.exception).startswith("404"))


class Commands(Base):
	def test_pause_in_bulk_form_takes_no_task_list(self):
		ledger = mock.Mock()
		self.patch(item_commands, "_submod", lambda name: ledger)
		for args in (["1,2", "--project", "Beta", "why"], ["--unassigned", "1,2"], ["T1,T2", "--project", "Beta"]):
			with self.subTest(args), self.assertRaises(SystemExit):
				item_commands.cmd_t_pause("t-pause", list(args))
		self.assertEqual(ledger.mock_calls, [])

	def test_a_number_with_the_other_letter_is_refused(self):
		for check, args in ((checks._check_t_done, ["Q1", "x"]), (checks._check_t_done, ["1,Q2", "x"]), (checks._check_q_one, ["T1"]),
		                    (checks._check_t_amend, ["Q1", "x"]), (checks._check_q_number_text, ["T1", "x"])):
			with self.subTest(args=args):
				self.assertTrue(check(args))
		for check, args in ((checks._check_t_done, ["T1,2", "x"]), (checks._check_q_one, ["q1"]), (checks._check_t_one, ["3"])):
			with self.subTest(args=args):
				self.assertIsNone(check(args))

	def test_close_status_auto_dry_run_closes_nothing(self):
		closing_ = mock.Mock()
		self.patch(agent_commands, "closing", closing_)
		agent_commands.cmd_close_status("close-status", ["--auto", "--dry-run"])
		closing_.close_auto.assert_called_once_with(True)
		self.assertIs(agent_commands.cmd_close_status("close-status", ["--auto", "--dy"]), table.NO_MATCH)
		self.assertEqual(closing_.close_auto.call_count, 1)
		agent_commands.cmd_close_status("close-status", ["--all", "why", "--dry-run"])
		closing_.close_all.assert_called_once_with("why", 24.0, True)


PCm = H.PC

if __name__ == "__main__":
	unittest.main()
