"""The code index writer refuses a database that another program wrote, and replaces it only with --force-root."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk.search import code_search as code, doc_search as doc
from smk.base.errors import KitError

FOREIGN = (
    {"schema": "4", "parser_sig": "a" * 40, "config": '{"extensions":[".py"]}', "root": "", "last_index": "1"},
    {"config": '{"extensions":[".py"]}|99', "root": "", "last_index": "1"},
    {"parser_sig": "b" * 40, "root": "", "last_index": "1"},
)


class ForeignIndex(unittest.TestCase):
    """A fork of the code search tool may share the database file; the kit must never wipe its rows by accident."""

    def setUp(self):
        """Give each test its own temporary folder and settings."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / "demo.py").write_text("def amber(): pass\n")
        self.db = str(self.base / "code.sqlite")
        for override in (patch.multiple(code, PROJECTS=None, project_config=lambda root: {"code_search": {"extensions": [".py"]}}),
                         patch.object(code, "db_path", return_value=self.db)):
            override.start()
            self.addCleanup(override.stop)

    def plant(self, meta):
        """Write a database with the fork's row and META (root = this project)."""
        with closing(code.connect()) as c:
            c.execute("delete from meta")
            c.execute("delete from sym")
            c.execute("insert into sym(path, name) values('fork.py', 'forkrow')")
            c.executemany("insert into meta values(?, ?)", [(k, v or str(self.root)) if k == "root" else (k, v) for k, v in meta.items()])
            c.commit()

    def index(self, *extra):
        """Run the index command on the test root."""
        code.cmd_index(code.parse_args(["index", "--root", str(self.root), *extra]), quiet=True)

    def names(self):
        """Return the sorted symbol names in the index."""
        with closing(sqlite3.connect(self.db)) as c:
            return sorted(r[0] for r in c.execute("select name from sym"))

    def test_foreign_index_refused(self):
        """An index of another tool is refused and stays unchanged."""
        for meta in FOREIGN:
            with self.subTest(meta=meta):
                self.plant(meta)
                self.assertIsNotNone(code.foreign_index(meta))
                with self.assertRaises(KitError) as e:
                    self.index()
                self.assertIn("not this kit's index", str(e.exception))
                self.assertEqual(self.names(), ["forkrow"])

    def test_force_root_replaces(self):
        """--force-root replaces an index of another tool."""
        self.plant(FOREIGN[0])
        self.index("--force-root")
        self.assertNotIn("forkrow", self.names())
        self.assertIn("amber", self.names())
        with closing(sqlite3.connect(self.db)) as c:
            meta = dict(c.execute("select k, v from meta"))
        self.assertIsNone(code.foreign_index(meta))
        self.index()  # the kit's own index updates without the flag
        self.assertIn("amber", self.names())

    def test_own_and_older_index_accepted(self):
        """Own indexes, also of an older schema, are not foreign."""
        self.assertIsNone(code.foreign_index({}))
        self.assertIsNone(code.foreign_index({"config": '{}|%d' % (code.SCHEMA - 1), "parser_sig": "c" * 64}))
        self.index()
        self.assertEqual(self.names(), ["amber"])

    def tables(self, path):
        """What the database PATH holds: its statements, journal mode and rows."""
        with closing(sqlite3.connect(path)) as c:
            return (c.execute("select sql from sqlite_master").fetchall(), c.execute("pragma journal_mode").fetchone()[0],
                    c.execute("select count(*) from files").fetchone()[0])

    def test_single_names_of_the_kit_are_no_ownership(self):
        """A database of another program with some of the kit's table names is refused before any write."""
        for script in ("create table files(path, mtime, kind)", "create table files(path text primary key, mtime real, kind text)",
                       "create table files(path, mtime, kind); create virtual table source_fts using fts5(x)",
                       "create table files(path, mtime, kind); create table sym(x); create table cls(x); create table ref(x); create table meta(k, v);"
                       "create virtual table fts using fts5(x)"):
            with self.subTest(script=script):
                Path(self.db).unlink(missing_ok=True)
                with closing(sqlite3.connect(self.db)) as c:
                    c.executescript(script + "; insert into files(path) values('theirs')")
                before = self.tables(self.db)
                empty = self.base / "empty"
                empty.mkdir(exist_ok=True)
                with self.assertRaises(KitError):
                    code.cmd_index(code.parse_args(["index", "--root", str(empty)]), quiet=True)
                self.assertEqual(self.tables(self.db), before)

    def test_an_unmarked_database_which_differs_in_one_thing_is_refused(self):
        """The complete tables of an earlier kit without the mark and one more column, table or index: another program's; nothing is written."""
        more = {"column": "alter table files add column invoice blob", "typed column": "alter table files add column stamp blob",
                "fts name": "create table fts_other(x)", "index": "create index files_mtime on files(mtime)", "meta": "create table invoice(x);"
                "insert into meta values('root', 'x')", "shadow name": "create table catalog_content(account)"}
        empty = self.base / "empty"
        empty.mkdir()
        for kind, module in (("code", code), ("doc", doc)):
            for what, script in more.items():
                with self.subTest(kind=kind, what=what):
                    path = str(self.base / (kind + what + ".sqlite"))
                    with patch.object(module, "db_path", return_value=path):
                        module.connect().close()
                    with closing(sqlite3.connect(path)) as c:
                        c.executescript("pragma application_id=0; create table if not exists meta(k text primary key, v text);" + script
                                        + "; insert into files(path) values('theirs')")
                    before = self.tables(path)
                    with patch.object(module, "db_path", return_value=path), self.assertRaises(KitError):
                        if kind == "doc":
                            doc.connect().close()
                        else:
                            code.cmd_index(code.parse_args(["index", "--root", str(empty)]), quiet=True)
                    self.assertEqual(self.tables(path), before)

    def test_the_tables_of_every_earlier_kit_are_accepted(self):
        """The first tables, written out here, alone; then with everything a later kit adds to them."""
        first = {"code": """create table if not exists files(path text primary key, mtime real, kind text);
    create table if not exists sym(id integer primary key, path text, module text, line int, kind text, name text, owner text, sig text, doc text);
    create index if not exists sym_name on sym(name);
    create index if not exists sym_owner on sym(owner);
    create index if not exists sym_path on sym(path);
    create table if not exists cls(sym int, name text, path text, super text, ifaces text);
    create index if not exists cls_name on cls(name);
    create index if not exists cls_super on cls(super);
    create table if not exists ref(kind text, name text, caller int, path text, line int);
    create index if not exists ref_name on ref(name, kind);
    create index if not exists ref_path on ref(path);
    create index if not exists ref_caller on ref(caller);
    create table if not exists meta(k text primary key, v text);
    create virtual table if not exists fts using fts5(name, owner, sig, doc, tokenize='unicode61');""",
                 "doc": """create table if not exists files(path text primary key, mtime real, size int);
    create table if not exists chunks(id integer primary key, path text, l1 int, l2 int, heading text, text text);
    create index if not exists chunks_path on chunks(path);
    create virtual table if not exists fts using fts5(heading, text, content='chunks', content_rowid='id', tokenize='porter unicode61');"""}
        for kind, module in (("code", code), ("doc", doc)):
            path = str(self.base / (kind + "-first.sqlite"))
            with closing(sqlite3.connect(path)) as c:
                c.executescript(first[kind])
                self.assertIsNone(code.moved.owner_problem(c, kind))
            with patch.object(module, "db_path", return_value=path):
                module.connect().close()  # adds the later tables
            with closing(sqlite3.connect(path)) as c:
                if kind == "code":
                    c.execute("alter table files add column stamp text")
                self.assertIsNone(code.moved.owner_problem(c, kind))

    def test_a_new_index_has_the_tables_of_its_kind(self):
        """A code index holds symbols and a document index holds text parts, neither those of the other one."""
        for kind, module in (("code", code), ("doc", doc)):
            path = str(self.base / (kind + "-new.sqlite"))
            with patch.object(module, "db_path", return_value=path), closing(module.connect()) as c:
                have = {r[0] for r in c.execute("select name from sqlite_master")}
            self.assertEqual(have & {"sym", "chunks"}, {"sym"} if kind == "code" else {"chunks"})

    def test_an_index_without_the_mark_is_taken_and_marked(self):
        self.index()
        with closing(sqlite3.connect(self.db)) as c:
            c.execute("pragma application_id=0")
        self.index()
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("pragma application_id").fetchone()[0], code.moved.MARKS["code"])
        self.assertEqual(self.names(), ["amber"])


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])
