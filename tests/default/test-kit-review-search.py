#!/usr/bin/env python3
"""Faults of the search index: a working copy's index folder, an interrupted first scan, another program's database and a parser
failure. A temporary project holds all files. Usage: python3 -I test-kit-review-search.py"""
import atexit, contextlib, io, json, os, shutil, sqlite3, sys, tempfile, unittest
from contextlib import closing
from types import SimpleNamespace
from unittest import mock
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrev-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "CODE_SEARCH_"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", SMK_SEARCH_NO_METRICS="1")
tkit.load("master")
from smk.base.errors import KitError  # noqa: E402
from smk.search import code_search as cs, copy_index as ci  # noqa: E402


def write(file, text):
	"""Write TEXT to FILE, creating its folder."""
	os.makedirs(os.path.dirname(file), exist_ok=True)
	with open(file, "w", encoding="utf-8") as f:
		f.write(text)


class Search(unittest.TestCase):
	def setUp(self):
		self.top = tempfile.mkdtemp(dir=TMP)
		self.main, self.db = os.path.join(self.top, "main"), os.path.join(self.top, "code.sqlite")
		write(os.path.join(self.main, "src", "a.py"), "def sample(): pass\n")
		for name, value in (("PROJECTS", None), ("COPY", None), ("ROOT", self.main), ("CFG", {}), ("history_excludes", list),
		                    ("db_path", lambda project=None: self.db)):
			patcher = mock.patch.object(cs, name, value if name != "history_excludes" else lambda: [])
			patcher.start()
			self.addCleanup(patcher.stop)

	def index(self):
		"""Index the project; returns the names of the symbols and what was printed."""
		args = SimpleNamespace(config=None, quick=False)
		with contextlib.redirect_stderr(io.StringIO()) as err, closing(cs.connect()) as c:
			cs._index_files(c, args, self.main, False, True, None, 2000000)
			return [name for name, in c.execute("select name from sym")], err.getvalue()

	def test_new_prefix_keeps_other_databases(self):
		copy = os.path.join(self.top, "copy")
		write(os.path.join(copy, "a.py"), "def sample(): pass\n")
		state = os.path.join(copy, ci.STATE)
		write(os.path.join(state, "copy.json"), json.dumps({"main": self.main, "prefix": "before"}))
		for name in ("notes.sqlite", "code.sqlite", "code.sqlite-wal", "docs.sqlite"):
			write(os.path.join(state, name), "x")
		with mock.patch.dict(os.environ, {ci.COPY_ENV: copy, ci.PREFIX_ENV: "src"}):
			ci.target(lambda: self.main, os.path.join(HERE, "session-master-kit"))
		self.assertEqual(sorted(n for n in os.listdir(state) if ".sqlite" in n and not n.endswith(".lock")), ["notes.sqlite"])

	def test_first_scan_can_be_repeated_after_an_interruption(self):
		self.index()
		folder = os.path.join(self.top, "part")
		write(os.path.join(folder, "a.py"), "def sample(): pass\n")
		copy = ci.Copy(folder, "src", self.main)
		main_db, self.db = self.db, copy.db("code")
		with closing(cs.connect()):
			pass
		self.assertEqual(ci.seed(copy, "code", main_db, self.db, lambda meta: True), 1)
		self.assertEqual(ci.seed(copy, "code", main_db, self.db, lambda meta: True), 0)

	def test_another_programs_database_is_not_changed(self):
		with closing(sqlite3.connect(self.db)) as c:
			c.execute("create table meta(k text primary key, v text)")
			c.execute("insert into meta values('schema', 'other')")
			c.commit()
		with open(self.db, "rb") as f:
			before = f.read()
		with self.assertRaises(KitError):
			self.index()
		with open(self.db, "rb") as f:
			self.assertEqual(f.read(), before)

	def test_file_is_read_again_after_a_parser_failure(self):
		self.index()
		write(os.path.join(self.main, "src", "a.py"), "def updated(): pass\n")
		reader = cs.data_module().registry.source("src/a.py")
		with mock.patch.object(type(reader), "parse", side_effect=RuntimeError("reader failed")):
			self.assertIn("parse error src/a.py", self.index()[1])
		self.assertEqual(self.index()[0], ["updated"])


if __name__ == "__main__":
	unittest.main()
