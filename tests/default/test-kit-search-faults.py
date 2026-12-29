#!/usr/bin/env python3
"""Readers and search on unusual input: fences, keys, lists, quotes, tags, shadowed builtins, literal "_" in names, broken files.
Usage: python3 -I test-kit-search-faults.py [KIT_ROOT]"""
import contextlib
import io
import os
import queue
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import master  # noqa: E402,F401  (sets the kit up for its modules)
from smk.readers import htmltags, markdown, props, python, yaml  # noqa: E402
from smk.readers import mapping  # noqa: E402
from smk.readers.base import Source  # noqa: E402
from smk.search import code_search, doc_search, grep_hint, helper_llm, index_use, index_watch, moved, vector_share  # noqa: E402


def source(name, text):
	return Source(name, text, text.encode())


class Readers(unittest.TestCase):
	def test_long_section_after_blank_lines_keeps_its_lines(self):
		text = "\n\n\n" + "".join("line %d\n\n" % i for i in range(20))
		chunks = markdown.MarkdownReader(40).parse(source("a.md", text)).chunks
		lines = text.split("\n")
		self.assertGreater(len(chunks), 2)
		for c in chunks:
			self.assertEqual(c[3].split("\n")[0], lines[c[0] - 1])

	def test_tilde_and_longer_fences_hide_headings(self):
		text = "# A\n~~~\n# no\n~~~\n````\n```\n# no\n````\n# B\n"
		self.assertEqual([c[2] for c in markdown.READER.parse(source("a.md", text)).chunks], ["A", "B"])

	def test_an_indented_run_of_marks_is_text(self):
		"""Four columns inside the text around it: of the page, or of a list item."""
		heads = lambda text: [c[2] for c in markdown.READER.parse(source("a.md", text)).chunks]
		for mark in ("~~~", "```"):
			self.assertEqual(heads("# A\n\n    %s\n\n# B\n" % mark), ["A", "B"])
			self.assertEqual(heads("# A\n\n\t%s\n\n# B\n" % mark), ["A", "B"])
			self.assertEqual(heads("# A\n1. one\n\n    {0}\n# no\n    {0}\n\n# B\n".format(mark)), ["A", "B"])
			self.assertEqual(heads("# A\n- one\n\ntext\n\n    %s\n\n# B\n" % mark), ["A", "B"])
			self.assertEqual(heads("# A\n   {0}\n# no\n   {0}\n# B\n".format(mark)), ["A", "B"])

	def test_keys_without_equals_and_odd_backslashes(self):
		rows = props.READER.parse(source("a.properties", "name value\nk=a\\\\\\\n b\n")).data
		self.assertEqual([(r[3], r[6]) for r in rows], [("name", "value"), ("k", "a\\\\b")])

	def test_yaml_top_list_and_hash_in_quotes(self):
		names = lambda text: str(yaml.READER.parse(source("a.yaml", text)).data)
		self.assertIn("beta", names("- name: beta\n"))
		self.assertIn("case #7", names('k: "case #7"  # c\n'))
		self.assertIn("don''t # stop", names("k: 'don''t # stop'  # c\n"))

	def test_yaml_entries_have_their_own_line_and_key(self):
		rows = lambda text: [(r.line, r.signature) for r in yaml.READER.parse(source("a.yaml", text)).data]
		for text, wanted in (
				("---\n- apple\n\n- cherry\n", [(2, "0 = apple"), (4, "1 = cherry")]),
				("- person:\n    name: Caro\n  age: 3\n- person:\n    name: Jo\n", [(1, "0.person {1}"), (2, "0.person.name = Caro"), (3, "0.age = 3"), (4, "1.person {1}"), (5, "1.person.name = Jo")]),
				("foo: val\nsecond: 2\nextra:\n  \"foo\": other\n", [(1, "foo = val"), (2, "second = 2"), (3, "extra {0}")]),
				("a:\n- x\n- y: 1\n  z: 2\nb: 3\n", [(1, "a {2}"), (2, "a.0 = x"), (3, "a.1.y = 1"), (4, "a.1.z = 2"), (5, "b = 3")]),
				("- a:\n  - x\n  b: 1\n- c:\n- d\n", [(1, "0.a {1}"), (2, "0.a.0 = x"), (3, "0.b = 1"), (4, "1.c {0}"), (5, "2 = d")]),
				("-\n  name: x\n-\n  - y\n", [(2, "0.name = x"), (4, "1.0 = y")])):
			with self.subTest(text):
				self.assertEqual([row for row in rows(text) if not row[1][0].isdigit() or not row[1].split(" ")[0].isdigit() or "=" in row[1]], wanted)

	def test_json_key_is_not_an_equal_value(self):
		locate = mapping._locator('{\n"a": "b",\n"b": 1}')
		self.assertEqual((locate("a"), locate("b")), (2, 3))

	def test_apostrophe_in_text_keeps_the_id(self):
		rows = htmltags.READER.parse(source("a.html", '<p>What\'s new</p>\n<!-- <b id="no"> -->\n<script>x = "<i id=no2>"</script><textarea><i id=no3></textarea>\n<div title="a>b" id="yes">\n')).definitions
		self.assertEqual([(r[2], r[0]) for r in rows], [("yes", 4)])

	def test_shadowed_builtins_are_calls(self):
		text = "import os as sum\nlist = factory\ndef f():\n    sum()\n    list()\n    len([])\n"
		refs = [r.name for r in python.READER.parse(source("a.py", text)).references]
		self.assertEqual(sorted(n for n in refs if n in ("sum", "list", "len")), ["list", "sum"])


class Search(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.dir = os.path.realpath(tmp.name)

	def db(self, sql, rows=()):
		c = sqlite3.connect(":memory:")
		c.row_factory = sqlite3.Row
		self.addCleanup(c.close)
		c.executescript(sql)
		for statement, values in rows:
			c.execute(statement, values)
		return c

	def test_one_pattern_in_a_list_and_cr_lines(self):
		c = self.db("create table ref(kind,name,x,path,line)")
		with patch.object(code_search, "CFG", {"data_files": {"ref_regex": ["<(\\w+)>"]}}):
			code_search.store_data(c, "a.xml", "<a>\r<b>\r\n<c>\n<d>")
		self.assertEqual([r[0] for r in c.execute("select line from ref")], [1, 2, 3, 4])

	def test_all_word_hits_stay_first(self):
		c = self.db("create table dent(id integer primary key, name, sig, text, extra); create virtual table dfts using fts5(name, sig, text, extra, content='')")
		for i, words in enumerate(("alpha beta " + "filler " * 200, "alpha", "beta"), 1):
			c.execute("insert into dent values(?,?,?,?,?)", (i, words, "", "", ""))
			c.execute("insert into dfts(rowid,name,sig,text,extra) values(?,?,?,?,?)", (i, words, "", "", ""))
		self.assertEqual(code_search.data_q(c, "alpha beta", 2)[0]["id"], 1)

	def test_underscore_in_a_section_name_is_literal(self):
		c = self.db("create table files(path); create table chunks(id integer primary key, path,l1,l2,heading,text)",
		            [("insert into files values(?)", (p,)) for p in ("x/axb.md", "x/a_b.md")] +
		            [("insert into chunks(path,l1,l2,heading,text) values(?,?,?,?,?)", (p, 1, 2, "H", p)) for p in ("x/axb.md", "x/a_b.md")])
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			doc_search.cmd_section(SimpleNamespace(file="a_b.md", heading="H", cap=1000), c)
		self.assertNotIn("axb", out.getvalue())
		self.assertIn("a_b", out.getvalue())

	def test_a_section_of_the_file_that_was_named(self):
		rows = [("docs/guide.md", 58, "Overview"), ("docs/guide.md", 70, "More to read"), ("x/docs/guide.md", 1, "Overview"), ("x/docs/guide.md", 9, "More"),
		        ("a/b.md", 5, "Overview"), ("c/b.md", 2, "Overview"), ("c/b.md", 3, "Overview")]
		c = self.db("create table files(path); create table chunks(id integer primary key, path,l1,l2,heading,text)",
		            [("insert into files values(?)", (p,)) for p in sorted({r[0] for r in rows})] +
		            [("insert into chunks(path,l1,l2,heading,text) values(?,?,?,?,?)", (p, n, n, h, "text %s %d" % (p, n))) for p, n, h in rows])
		for name, heading, first, count, others in (
				("docs/guide.md", "Overview", "## Overview  [docs/guide.md:58-58]", 1, ""), ("docs/guide.md", "More", "## More to read  [docs/guide.md:70-70]", 1, ""),
				("b.md", "Overview", "## Overview  [a/b.md:5-5]", 1, "same section in: c/b.md"), ("c/b.md", "Overview", "## Overview  [c/b.md:2-3]", 2, "")):
			with self.subTest(name=name, heading=heading):
				out = io.StringIO()
				with contextlib.redirect_stdout(out):
					self.assertEqual(doc_search.cmd_section(SimpleNamespace(file=name, heading=heading, cap=1000), c), count)
				lines = out.getvalue().splitlines()
				self.assertEqual((lines[0], [x for x in lines if x.startswith("same section")]), (first, [others] if others else []))

	def test_lock_that_is_no_object_expires(self):
		path = os.path.join(self.dir, "lock")
		with open(path, "w") as f:
			f.write("[]")
		os.utime(path, (1, 1))
		self.assertTrue(helper_llm._lock_expired(path))

	def test_reachability_check_is_part_of_the_time(self):
		seen, clock = [], [100.0]

		def slow(cfg, timeout=None):
			seen.append(timeout)
			clock[0] += 0.05

		with patch.object(helper_llm, "check_reachable", slow), patch.object(helper_llm, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
				patch.object(helper_llm, "chat", lambda *a, **k: seen.append(k["timeout"]) or "x"):
			helper_llm._http_chat({"connect_timeout": 1.5}, self.dir, "p", None, "m", 0.3, False)
		self.assertLessEqual(seen[0], 0.3)
		self.assertLess(seen[1], 0.29)

	def test_parallel_hints_stay_within_the_limit(self):
		real = os.listdir
		calls = []

		def stale(folder):
			calls.append(1)
			return [] if len(calls) == 1 else real(folder)

		for i in range(grep_hint.SESSION_HINTS):
			grep_hint._claim(self.dir, "s", "n%d" % i)
		with patch.object(grep_hint.os, "listdir", stale):
			self.assertFalse(grep_hint._claim(self.dir, "s", "late"))
		self.assertEqual(len(real(os.path.join(self.dir, "index-hints"))), grep_hint.SESSION_HINTS)

	def test_show_and_refs_count_as_index_calls(self):
		self.assertTrue({"show", "refs"} <= index_use.SEARCHES["code-search.py"])

	def test_index_whose_folder_cannot_be_read_is_refused(self):
		c = self.db("create table meta(other)")
		with self.assertRaises(moved.KitError):
			moved.pin(None, c)

	def test_zero_is_not_a_public_project(self):
		with self.assertRaises(vector_share.KitError):
			vector_share._settings("home", self.dir, {"private": 0}, "rag", None)

	def test_batch_is_closed_and_unsent_keys_are_not_awaited(self):
		closed = []

		class Batch(index_watch._Batch):
			def close(self):
				closed.append(1)

		registry = SimpleNamespace(rows=["a"], folder=lambda key: self.dir)

		def fail(*a):
			raise ValueError("publish")

		with patch.object(index_watch, "_providers", lambda: SimpleNamespace(project_registry=lambda here: registry)), \
				patch.object(index_watch, "_Batch", lambda keys, env: Batch([], env)), patch.object(index_watch, "HERE", self.dir), \
				patch.object(index_watch, "ROOT", self.dir), patch.object(index_watch, "SCRIPTS", ()):
			with self.assertRaises(ValueError):
				index_watch.one_round([], fail)
		self.assertEqual(closed, [1])
		batch = index_watch._Batch([], {})
		batch.keys = {"b"}
		batch.child = SimpleNamespace(poll=lambda: 0, kill=lambda: None)
		batch.lines = queue.Queue()
		batch.lines.put("done b x.py")
		self.assertEqual(batch.next("a"), [])
		self.assertFalse(batch.lines.empty())


if __name__ == "__main__":
	unittest.main()
