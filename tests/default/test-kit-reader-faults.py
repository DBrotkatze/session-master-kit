#!/usr/bin/env python3
"""A heavy run starts only with a saved slot; and readers that share or narrow their work give the same results as before: running agents
of a registry, one section of a document index, the disk panel, the statistics rows of the facts. Usage: python3 -I test-kit-reader-faults.py [KIT_ROOT]"""
import contextlib
import json
import os
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import master  # noqa: E402
from smk.base import flat, reuse  # noqa: E402
from smk.gate import search  # noqa: E402
from smk.session import home  # noqa: E402
from smk.upkeep import disk_use, facts  # noqa: E402
RUNS = flat.submod("machine_runs")


class Slots(unittest.TestCase):
	"""Waiting for a slot, with an invented clock and store."""

	def wait_for_slot(self, failures):
		"""(taken, ids of the slots, ids of the queue) when the holder ends after a second and the next FAILURES writes fail."""
		row = dict(pid=1, project="p", state="s", quiet=False)
		store, clock, left = {"slots": [dict(row, id="holder")], "queue": []}, [0.0], [failures]

		def update(_name, change):
			"""Save what CHANGE returns, or fail before that."""
			new = change(store)
			if new is not None:
				if clock[0] and left[0]:
					left[0] -= 1
					raise OSError("invented")
				store.update(new)

		def sleep(seconds):
			"""Time goes on; the holder ends."""
			clock[0] += seconds
			store["slots"] = [s for s in store["slots"] if s["id"] != "holder"]
		fake = SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0], sleep=sleep)
		with patch.multiple(RUNS, _update=update, _read=lambda _name: store, _stale=lambda *_a: False, _gone=lambda *_a: False, time=fake,
		                    settings=lambda: {"max_heavy_runs": 1}, _tell=lambda _text: None, _say=lambda _text: None), \
				patch.object(RUNS.observations, "waiting", lambda *_a, **_k: contextlib.nullcontext()):
			taken = RUNS._acquire(dict(row, id="me", what="x", since="now", minutes=None), 60)
		return taken, [s["id"] for s in store["slots"]], [t["id"] for t in store["queue"]]

	def test_a_slot_that_could_not_be_saved(self):
		"""It is not taken: the ticket waits on, until the next write that works or the end of its time."""
		self.assertEqual(self.wait_for_slot(0), (True, ["me"], []))
		self.assertEqual(self.wait_for_slot(2), (True, ["me"], []))
		self.assertEqual(self.wait_for_slot(10 ** 6), (False, [], ["me"]))


class Readers(unittest.TestCase):
	"""One folder per test."""

	def setUp(self):
		"""Make the folder."""
		self.tmp = os.path.realpath(tkit.temp_dir("kit-readers-"))

	def test_running_agents(self):
		"""The same names on every read, parsed once for the same bytes; a change, damage or another type is seen at once."""
		path = os.path.join(self.tmp, "procs.json")
		rows = [dict(kind="agent", agent="a", pid=1), dict(kind="agent", agent="gone", pid=2, ended="x"), dict(kind="agent", agent="old", archived=True),
		        dict(kind="run", pid=3), "text", None, dict(kind="agent", agent_id="b", status="s.md"), dict(kind="agent"), dict(kind="agent", agent="idle", pid=4)]
		looked, parsed, real = [], [], json.loads

		def state(row):
			"""The state of ROW, which may change it."""
			looked.append(row.pop("status", None))
			return "DONE" if row.get("agent") == "idle" else "RUNNING"

		def names():
			"""One read."""
			with patch.object(RUNS.M, "agent_state", state, create=True), patch.object(RUNS.json, "loads", lambda *a, **k: parsed.append(1) or real(*a, **k)):
				return RUNS.agents({"state": self.tmp, "project": "/p"})
		self.assertEqual(names(), [])
		tkit.write(path, json.dumps(rows))
		self.assertEqual(names(), ["a", "b"])
		with reuse.on():
			parsed.clear()
			self.assertEqual([names() for _ in range(3)], [["a", "b"]] * 3)
			self.assertEqual(looked[-3], os.path.join("/p", "s.md"))
			self.assertEqual(len(parsed), 1)
			tkit.write(path, json.dumps(rows[:1]))
			self.assertEqual(names(), ["a"])
			for bad in ("{", "{}", "7"):
				tkit.write(path, bad)
				self.assertEqual(names(), [], bad)
			os.unlink(path)
			self.assertEqual(names(), [])

	def test_a_section(self):
		"""The answers of the narrowed query are those of a look at every part: also for a name that many files have."""
		db = sqlite3.connect(":memory:")
		self.addCleanup(db.close)
		db.row_factory = sqlite3.Row
		db.executescript("create table files(path text primary key); create table chunks(id integer primary key, path text, l1 int, l2 int, heading text, text text);")
		paths = ["a.md", "docs/a.md", "docs/xa.md", "docs/a_b.md", "docs/aXb.md", "\u00fc/\u00e4.md", "A.md"] + ["d%02d/many.md" % n for n in range(20)]
		db.executemany("insert into files values (?)", [(p,) for p in paths])
		db.executemany("insert into chunks(path, l1, l2, heading, text) values (?,?,?,?,?)",
		               [(p, n, n + 1, head, "%s %d" % (p, n)) for p in paths for n, head in enumerate(("Usage", "Usage notes", "USAGE", "Other"))])
		plans, hidden = [], {"a.md", "d00/many.md"}

		class Index:
			"""The index without its checks of files."""
			@staticmethod
			def shown(rows, limit):
				"""Leave out the hidden ones."""
				return [dict(r) for r in rows if r["path"] not in hidden][:limit]
		index = Index()
		index.db = SimpleNamespace(execute=lambda sql, args=(): plans.append(sql) or db.execute(sql, args))

		def whole(name, heading):
			"""The section by a look at every part."""
			rows = db.execute("select * from chunks where instr(lower(heading), lower(?)) order by path, l1, id", (heading,))
			found = index.shown((r for r in rows if r["path"] == name or r["path"].endswith("/" + name)), search.SCAN)
			found = [r for r in found if r["heading"].lower() == heading.lower()] or found
			return [(r["path"], r["text"]) for r in found if (r["path"], r["heading"]) == (found[0]["path"], found[0]["heading"])]
		for name in ("a.md", "docs/a.md", "a_b.md", "\u00e4.md", "many.md", "d03/many.md", "none.md", "", "%.md"):
			for heading in ("usage", "Usage n", "other", "nothing"):
				lines, parts = search.docs_section(index, name, heading)
				wanted = whole(name, heading)
				self.assertEqual((parts, lines[1:]), (len(wanted), ["\n".join(text for _, text in wanted)] if wanted else []), (name, heading))
				self.assertTrue(not wanted or "[%s:" % wanted[0][0] in lines[0])
		plans.clear()
		search.docs_section(index, "a.md", "usage")
		self.assertIn(" in (", plans[-1])

	def test_the_disk_panel(self):
		"""The table is read once per scan; a missing or damaged file is not kept, and a caller may change its answer."""
		path = os.path.join(self.tmp, disk_use.CACHE)
		sizes = {"p": {"job%d" % n: n for n in range(12)}, "q": {}}
		reads, real = [], disk_use.locking.read_json
		with patch.object(home, "STATE", self.tmp), patch.object(disk_use, "_BUSY", SimpleNamespace(acquire=lambda **_k: False)), reuse.on(), \
				patch.object(disk_use.locking, "read_json", lambda *a: reads.append(a) or real(*a)):
			self.assertEqual(disk_use.panel(), {"at": None, "projects": {}})
			tkit.write(path, "{")
			self.assertEqual([disk_use.panel(), disk_use.panel()], [{"at": None, "projects": {}}] * 2)
			self.assertEqual(len(reads), 3)
			disk_use.locking.write_json(path + ".x", {"at": 5, "full": 5, "projects": sizes, "folders": {}})
			os.replace(path + ".x", path)
			reads.clear()
			for _ in range(3):
				seen = disk_use.panel()
				self.assertEqual((seen["at"], seen["projects"]["p"]["total"], seen["projects"]["q"]), (5, 66, {"total": 0, "largest": []}))
				self.assertEqual([size for _, size in seen["projects"]["p"]["largest"]], list(range(11, 1, -1)))
				seen["projects"]["p"]["largest"].clear()
				seen["projects"].clear()
			self.assertEqual(len(reads), 1)
			os.unlink(path)
			self.assertEqual(disk_use.panel(), {"at": None, "projects": {}})

	def test_statistics_rows(self):
		"""Every whole or damaged line as before, without the large lists; a missing file has no rows, another error is raised."""
		path = os.path.join(self.tmp, "rows.jsonl")
		big = {"targets": list(range(50)), "file": "a", "input": 3}
		with open(path, "wb") as f:
			f.write(json.dumps(big).encode() + b"\n\n  \r\nnot json\n[1]\n" + b'{"file": "b\xff", "model": null}\r\n' + b"[" * 200000 + b'\n{"file": "last"}')
		self.assertEqual(list(facts._rows(path)), [{"file": "a", "input": 3}, {"file": "b\ufffd", "model": None}, {"file": "last"}])
		self.assertEqual(list(facts._rows(path + ".none")), [])
		with self.assertRaises(OSError):
			list(facts._rows(self.tmp))


if __name__ == "__main__":
	unittest.main()
