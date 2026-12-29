#!/usr/bin/env python3
"""Work which is left out when nothing needs it: every check counts the work and compares the answer with the full one.
Usage: python3 -I test-kit-gains.py [KIT_ROOT]"""
import contextlib
import io
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import dashfix as F  # noqa: E402
sys.path.pop(0)
os.environ.setdefault("DASHFIX_PLUGINS", "")
F.build()
os.environ.update(F.ENV)
sys.path.insert(0, F.KIT)
tkit.load_path("gains_master", F.MASTER)
D = tkit.load_path("gains_dashboard", F.DASH)
from smk.dashboard import shared  # noqa: E402
shared.ledger.ledger_path()	# the ledger gets its host

from smk.base import reuse  # noqa: E402
from smk.agents import workdirs  # noqa: E402
from smk.copies import joining  # noqa: E402
from smk.dashboard import metrics_sqlite  # noqa: E402
from smk.jobqueue import starts  # noqa: E402
from smk.ledger import replay  # noqa: E402
from smk.providers import transcripts  # noqa: E402
from smk.search import data_index, log_config, log_search, walked  # noqa: E402


class Gains(unittest.TestCase):
	def test_queue_check_counts_tokens_only_for_an_own_budget(self):
		quota = starts.submod("provider_quota")
		counted = []
		for budgets, expected in (({}, 0), ({"gpt": {"daily_token_budget": 5}}, 0), ({"claude": {"daily_token_budget": 5}}, 1)):
			del counted[:]
			with mock.patch.object(starts.home, "CONFIG", {"provider_quotas": {"budgets": budgets}}), \
			     mock.patch.object(quota, "_shared_stats_usage", side_effect=lambda *a: counted.append(a) or {}):
				starts.provider_block("claude", {"provider": "claude"}, "agent", {"min_quota_pct": 0})
			self.assertEqual(len(counted) > 0, bool(expected), budgets)

	def test_folder_size_is_the_one_of_a_walk(self):
		top = os.path.join(F.TMP, "gain-size")
		for name, size in (("a", 3), ("sub/b", 5), ("sub/deep/c", 7), ("zub/d", 11)):
			os.makedirs(os.path.dirname(os.path.join(top, name)), exist_ok=True)
			Path(top, name).write_bytes(b"x" * size)
		if os.name != "nt":
			os.symlink("sub", os.path.join(top, "folder-link"))	# listed by a walk, neither counted nor entered
			os.symlink("a", os.path.join(top, "file-link"))
			os.symlink("nowhere", os.path.join(top, "dead-link"))

		def walked_size(limit):
			sizes = []
			for folder, _dirs, files in os.walk(top):
				for name in files:
					sizes.append(os.lstat(os.path.join(folder, name)).st_size)
					if len(sizes) >= limit:
						return ">%d files, >%.1f MB" % (limit, sum(sizes) / 1048576)
			return "%d files, %.1f MB" % (len(sizes), sum(sizes) / 1048576)
		for limit in (200000, 1, 3):
			self.assertEqual(workdirs.dir_size_text(top, limit), walked_size(limit), limit)
		self.assertEqual(workdirs.dir_size_text(os.path.join(top, "a")), "0 files, 0.0 MB")

	def test_round_resolves_paths_as_the_disk_does(self):
		top = os.path.realpath(os.path.join(F.TMP, "gain-real"))
		os.makedirs(os.path.join(top, "x", "y"), exist_ok=True)
		Path(top, "x", "y", "f").write_text("f", encoding="utf-8")
		names = ["x/y/f", "x/y", "x/y/none", "none/f"]
		if os.name != "nt":
			os.symlink(os.path.join(top, "x"), os.path.join(top, "link"))
			os.symlink("y/f", os.path.join(top, "x", "file-link"))
			names += ["link/y/f", "link/y/none", "x/file-link", "link"]
		walked.begin()
		try:
			for name in names * 2:
				path = os.path.join(top, name)
				self.assertEqual(walked.realpath(path), os.path.realpath(path), name)
		finally:
			walked.end()

	def test_unchanged_transcript_is_not_opened_again(self):
		path = os.path.join(F.TMP, "gain-transcript.jsonl")
		line = json.dumps({"type": "assistant", "sessionId": "s", "uuid": "u", "message": {"role": "assistant", "content": []}}) + "\n"
		Path(path).write_text(line, encoding="utf-8")
		opened, real = [], open

		def counting(file, *args, **kw):
			opened.append(file)
			return real(file, *args, **kw)
		with mock.patch.object(transcripts, "open", counting, create=True):
			first = transcripts.detect_transcript_format(path)
			self.assertEqual(transcripts.detect_transcript_format(path), first)
			self.assertEqual(opened.count(path), 1)
			with real(path, "a", encoding="utf-8") as f:
				f.write(line)
			transcripts.detect_transcript_format(path)
			self.assertEqual(opened.count(path), 2)

	def test_window_split_reads_no_agent_run(self):
		row = {"provider": "claude", "start": "2026-01-01T10:00", "kind": "agent", "input": 5, "output": 2, "fresh": 7,
		       "total_in": 5, "duration_s": 9, "tools": {"Bash": {"calls": 1, "seconds": 2}}}
		scope = D.M.report_data.__globals__
		read, real = [], scope["_jsonl"]
		with mock.patch.dict(scope, _jsonl=lambda p: read.append(p) or real(p)):
			full = D.M.report_data(0, 2 ** 32, events=[], stats_rows=[row])
			self.assertTrue(read)
			del read[:]
			part = D.M.report_data(0, 2 ** 32, events=[], stats_rows=[row], providers_only=True)
		self.assertEqual(read, [])
		self.assertEqual(part[0]["provider"], full[0]["provider"])
		for key in ("fresh", "in", "est_usd", "sessions", "agents", "reviews"):
			self.assertEqual(part[2][key], full[2][key], key)
		self.assertEqual(part[2].get("unpriced"), full[2].get("unpriced"))

	def test_rewritten_statistics_parse_the_changed_line_only(self):
		path = os.path.join(F.TMP, "gain-rows.jsonl")
		rows = [{"n": i, "targets": [{"what": "x" * 50}]} for i in range(20)]

		def write():
			Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n", encoding="utf-8")
		packed, real = [], reuse._packed
		with reuse.on():
			write()
			reuse.jsonl_rows(path)
			rows[3]["n"] = 1000
			rows.insert(10, dict(rows[5]))
			write()
			with mock.patch.object(reuse, "_packed", side_effect=lambda raw: packed.append(raw) or real(raw)):
				kept = reuse.jsonl_rows(path)
		self.assertEqual([r["n"] for r in kept], [r["n"] for r in rows])
		self.assertEqual([reuse.field(r, "targets") for r in kept], [r["targets"] for r in rows])
		# the changed line, the second copy of the doubled one and the line without JSON
		self.assertEqual(len(packed), 3)

	def test_removed_names_are_searched_only_when_asked(self):
		join = joining.Join(F.TMP, memory=False, record=False)
		parsed, real = [], joining.defined
		with mock.patch.object(joining, "defined", side_effect=lambda *a: parsed.append(a) or real(*a)):
			join.note_names("p1.patch", "a.py", b"def alpha():\n\tpass\n", b"x = 1\n")
			join.note_names("p2.patch", "note.txt", b"a", b"b")
			self.assertEqual(parsed, [])
			self.assertEqual(join.names, [("alpha", "a.py", "p1.patch")])
			self.assertEqual(join.names, [("alpha", "a.py", "p1.patch")])
			self.assertEqual(len(parsed), 2)
			for i in range(joining.UNREAD_MOST):
				join.note_names("p3.patch", "b.py", b"def beta():\n\tpass\n", b"")
			self.assertEqual(len(join._unread), 0)

	def test_task_waits_replay_questions_only_for_a_question_wait(self):
		events = [{"kind": "q", "event": "add", "id": 1, "title": "a", "text": "b", "date": "2026-01-01"},
		          {"kind": "q", "event": "add", "id": 2, "title": "c", "text": "d", "date": "2026-01-01"},
		          {"kind": "q", "event": "answer", "id": 2, "text": "yes", "date": "2026-01-02"},
		          {"kind": "t", "event": "add", "id": 1, "title": "e", "text": "f", "date": "2026-01-01"},
		          {"kind": "t", "event": "add", "id": 2, "title": "g", "text": "h", "date": "2026-01-01"}]
		seen, real = [], replay._replay
		with mock.patch.object(replay, "_replay", side_effect=lambda kind, *a, **kw: seen.append((kind, kw.get("numbers_only", False))) or real(kind, *a, **kw)):
			replay.ledger_replay("t", events + [{"kind": "t", "event": "block", "id": 2, "on": ["T1"]}])
			self.assertEqual(seen, [("t", False)])
			del seen[:]
			waits = {}
			replay.ledger_replay("t", events + [{"kind": "t", "event": "block", "id": 2, "on": ["Q1", "Q2"]}], dependencies=waits)
			self.assertEqual(seen, [("t", False), ("q", True)])
		self.assertEqual(waits[2]["questions"], [1])
		self.assertEqual(real("q", events, numbers_only=True), {"Q%d" % replay.q_num(b) for b in real("q", events)[0]})

	def test_names_share_one_pass_over_the_files(self):
		root = Path(F.TMP) / "gain-refs"
		root.mkdir(exist_ok=True)
		(root / "a.py").write_text("def one():\n\ttwo()\n", encoding="utf-8")
		(root / "b.py").write_text("one = two\n", encoding="utf-8")
		paths = ["a.py", "b.py"]
		alone = [data_index.find_source_refs(root, paths, [(n, {})], 10 ** 6)[0] for n in ("one", "two")]
		read, real = [], data_index.read_source
		with mock.patch.object(data_index, "read_source", side_effect=lambda *a: read.append(a[1]) or real(*a)):
			both = data_index.find_source_refs(root, paths, [("one", {}), ("two", {})], 10 ** 6)
		self.assertEqual(read, paths)
		self.assertEqual(both, alone)

	def test_panel_lists_the_session_log_database(self):
		folder = Path(metrics_sqlite.folders.index_folder(D.M.PROJECT, D.M.STATE))
		folder.mkdir(parents=True, exist_ok=True)
		with contextlib.closing(sqlite3.connect(folder / "logs.sqlite")) as db:
			db.execute("create table sample(id integer)")
		rows = {os.path.realpath(r["path"]): r["label"] for r in D._collect_sqlite_stats()["dbs"]}
		self.assertEqual(rows.get(os.path.realpath(folder / "logs.sqlite")), "Session logs")

	def test_panel_shows_the_query_times_of_the_session_logs(self):
		"""Also when `log_search.db` names a file outside the folders of the panel; another project does not see them."""
		def panel(project=None):
			metrics_sqlite._DISCOVER_CACHE.clear()
			return {os.path.realpath(r["path"]): r for r in D._collect_sqlite_stats(project)["dbs"]}

		beside = Path(metrics_sqlite.folders.index_folder(D.M.PROJECT, D.M.STATE)) / "logs.sqlite"
		away = Path(os.path.realpath(F.TMP)) / "elsewhere" / "my-logs.sqlite"
		for db, block in ((beside, {}), (away, {"db": str(away)})):
			with self.subTest(db=str(db)), mock.patch.dict(D.M.CONFIG, {"log_search": block}), \
			     mock.patch.object(log_config, "_CURRENT", [mock.Mock(db=str(db), state=D.M.STATE)]), mock.patch.dict(os.environ):
				os.environ.pop("SMK_SEARCH_NO_METRICS", None)
				db.parent.mkdir(parents=True, exist_ok=True)
				with contextlib.closing(sqlite3.connect(db)) as made:
					made.execute("create table if not exists sample(id integer)")
				before = (panel().get(str(db)) or {}).get("query_count", 0)
				log_search.record("said", 12.5, True, 3)
				row = panel()[str(db)]
				self.assertEqual((row["label"], row["query_count"], row["last_op"], row["last_query_ms"]), ("Session logs", before + 1, "said", 12.5))
				if getattr(D.M, "PROJECTS", None):
					self.assertNotIn(str(db), panel("another"))


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
