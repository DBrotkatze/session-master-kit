#!/usr/bin/env python3
"""Readings that must not show wrong numbers or an old state: usage figures, quota checks, model summaries, estimates, work folder cleanup.
Usage: python3 -I test-kit-read-faults.py [KIT_ROOT]"""
import contextlib
import json
import marshal
import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import master  # noqa: E402,F401  (sets the kit up for its modules)
import providers as P  # noqa: E402
import provider_quota as Q  # noqa: E402
from smk.usage import context_tuning, model_quality, reporting, session_stats  # noqa: E402
from smk.upkeep import work_sweep  # noqa: E402
import system_optimisations as so  # noqa: E402


class Base(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.dir = os.path.realpath(tmp.name)

	def write(self, name, text):
		path = os.path.join(self.dir, name)
		os.makedirs(os.path.dirname(path), exist_ok=True)
		with open(path, "w", encoding="utf-8") as f:
			f.write(text)
		return path


class Usage(Base):
	def test_folder_in_place_of_the_statistics_is_not_full_budget(self):
		os.mkdir(os.path.join(self.dir, "session-stats.jsonl"))
		config = {"provider_quotas": {"budgets": {"claude": {"weekly_tokens": 1000}}}}
		with patch.object(Q, "load_quota_overrides", lambda *a: {}):
			stats = Q._collect_local_stats_usage(self.dir, config=config, now=time.time())
		self.assertIsInstance(stats, Q._UnreadableStats)

	def test_wrong_cache_contents_are_rebuilt(self):
		path = self.write("session-stats.jsonl", '{"a": 1}\n')
		import hashlib
		data = open(path, "rb").read()
		with open(os.path.join(self.dir, Q.STATS_CACHE), "wb") as f:
			f.write(marshal.dumps((len(data), hashlib.sha1(data).digest(), {"x": 1})))
		self.assertEqual(Q._collect_local_stats_usage(self.dir, now=time.time())["claude"]["tokens_7d"], 0)

	def test_two_writers_use_two_temporary_files(self):
		path = self.write("session-stats.jsonl", '{"a": 1}\n')
		seen = []
		with patch.object(Q.PC, "replace_atomic", lambda src, dst: seen.append(src)):
			Q._latest_stats_from_disk(self.dir, path)
			Q._latest_stats_from_disk(self.dir, path)
		self.assertEqual(len(set(seen)), 2)

	def test_supplement_with_unpriced_names(self):
		local = {p: dict(tokens_24h=1, tokens_7d=1, usd_24h=0.0, usd_7d=0.0, sessions_7d=1, unpriced_24h=["a"]) for p in P.provider_ids()}
		with patch.object(Q, "_collect_local_stats_usage", lambda *a, **k: local), patch.object(Q, "load_quota_overrides", lambda *a: {}), \
				patch.object(Q, "probe_provider_quota", lambda p, _stats=None, **k: dict(_stats[p])):
			out = Q.probe_all_providers(self.dir, {}, {}, providers=["claude"], usage_stats={"claude": {"tokens_24h": 2}})
		self.assertEqual((out["claude"]["tokens_24h"], out["claude"]["unpriced_24h"]), (3, ["a"]))

	def test_overlapping_checks_keep_cached_only(self):
		first_in, second_in, first_out = threading.Event(), threading.Event(), threading.Event()
		seen, waits, errors = [], [], []

		def probe(prov, **k):
			if threading.current_thread().name == "first":
				first_in.set()
				waits.append(second_in.wait(5))
			else:
				second_in.set()
				waits.append(first_out.wait(5))
				seen.append(Q.cache_only())
			return {"status": "ok"}

		def check():
			try:
				Q.provider_usable("claude", self.dir, {}, {"enabled_providers": ["claude"], "follow_master_only": False}, reserve=False)
			except Exception as error:	# it would end the thread unseen
				errors.append(error)

		with patch.object(Q, "probe_provider_quota", probe), patch.object(Q.P, "detect_provider_available", lambda p: True), \
				patch.dict(os.environ, {"SMK_QUOTA_CACHE_ONLY": ""}):
			a, b = threading.Thread(target=check, name="first"), threading.Thread(target=check)
			a.start()
			waits.append(first_in.wait(5))
			b.start()
			a.join(5)
			first_out.set()
			b.join(5)
			self.assertEqual((waits, errors), ([True] * 3, []))
			self.assertEqual((seen, Q.cache_only()), ([True], False))

	def test_one_assessment_counts_once_per_provider_and_model(self):
		records = [{"quality": 5, "models": 2}, {"quality": 1, "models": 1}]
		models = [{"provider": "p", "model": "m"}, {"provider": "p", "model": "n"}, {"provider": "p", "model": "m"}]
		with patch.object(model_quality, "load_records", lambda *a: records), patch.object(model_quality, "normalize_models", lambda n: models[:n + 1] if n == 2 else models[:1]):
			rows = model_quality.summarize_by_provider_and_model(self.dir)
		self.assertEqual((rows["by_provider"]["p"]["count"], rows["by_provider"]["p"]["avg_quality"], rows["by_model"]["m"]["count"]), (2, 3, 2))

	def test_unusable_tuning_result_is_stale(self):
		ledger = self.write("ledger", "x")
		os.utime(ledger, (1, 1))
		self.write(os.path.basename(context_tuning.tuned_path(self.dir)), "{}")
		self.assertTrue(context_tuning.is_stale(self.dir, {}, ledger=ledger))

	def test_replaced_ledger_with_the_same_time_is_read_again(self):
		from smk.ledger import progress
		path = self.write("ledger", "a")
		os.utime(path, (5, 5))
		loads = []
		with patch.object(reporting, "M", SimpleNamespace(ledger_path=lambda: path)), patch.object(progress, "load", lambda: loads.append(1)), \
				patch.object(progress, "rows", lambda state: []):
			reporting._ACTIVE_CACHE.clear()
			reporting._EST_CACHE.clear()
			reporting.active_rows()
			reporting.estimate_rows()
			os.remove(path)
			self.write("ledger", "bb")
			os.utime(path, (5, 5))
			reporting.active_rows()
			reporting.estimate_rows()
		self.assertEqual(len(loads), 4)

	def test_sibling_folder_is_not_inside(self):
		root = os.path.join(self.dir, "proj")
		provider = SimpleNamespace(transcript_dir=lambda cwd: root)
		with patch.object(session_stats.P, "iter_providers", lambda: [provider]):
			other = root + "-other" + os.sep + "a.jsonl"
			self.assertEqual(session_stats._ledger_file(other), other)

	def test_files_of_one_name_in_two_providers_are_two_transcripts(self):
		"""Refreshing the row of one keeps the row of the other, also when one folder's name begins like the other's, and whichever is first."""
		ledger = os.path.join(self.dir, "stats.jsonl")
		for order in (("log", "logs"), ("logs", "log"), ("left", "right")):
			providers = [SimpleNamespace(name=name, transcript_dir=lambda cwd, name=name: os.path.join(self.dir, name)) for name in order]
			with patch.object(session_stats.P, "iter_providers", lambda: providers), patch.object(session_stats, "LEDGER", ledger), \
					patch.object(session_stats, "STATE", self.dir):
				def row(name, size):
					return {"file": session_stats._ledger_file(os.path.join(self.dir, name, "one.jsonl")), "provider": name, "size": size, "mtime_ns": size}

				former = os.path.join("..", order[1], "one.jsonl") if order[1].startswith(order[0]) else "one.jsonl"	# as 15.11.0 named it
				self.write("stats.jsonl", "".join(json.dumps(r) + "\n" for r in ({"file": "one.jsonl", "provider": order[0], "size": 1, "mtime_ns": 1},
				                                                               {"file": former, "provider": order[1], "size": 1, "mtime_ns": 1})))
				for name, sizes in ((order[0], [1, 2]), (order[1], [2, 2])):
					session_stats.upsert([row(name, 2)])
					self.assertEqual(sorted(r["size"] for r in session_stats._read_rows()), sizes, order)
				self.write("stats.jsonl", json.dumps({"file": "one.jsonl", "size": 1, "mtime_ns": 1}) + "\n")	# of a kit that wrote no provider
				session_stats.upsert([row(order[0], 2)])
				self.assertEqual([r["size"] for r in session_stats._read_rows()], [2])

	def test_saved_name_of_a_sibling_folder_is_the_same_transcript(self):
		"""A row saved as "../proj-other/a.jsonl" is replaced, not counted a second time, also when it is archived."""
		roots = [os.path.join(self.dir, "none"), os.path.join(self.dir, "proj"), os.path.join(self.dir, "logs")]
		providers = [SimpleNamespace(transcript_dir=lambda cwd, root=root: root) for root in roots]
		other = os.path.join(self.dir, "proj-other", "a.jsonl")
		second = os.path.join(self.dir, "logs-more", "a.jsonl")
		ledger = os.path.join(self.dir, "stats.jsonl")
		with patch.object(session_stats.P, "iter_providers", lambda: providers), patch.object(session_stats, "LEDGER", ledger), \
				patch.object(session_stats, "STATE", self.dir):
			old = [{"file": os.path.relpath(other, roots[1]), "fresh": 100, "size": 1, "mtime_ns": 1, "session": "s"},
			       {"file": os.path.relpath(second, roots[2]), "fresh": 7, "size": 1, "mtime_ns": 1, "session": "t"}]
			self.write("stats.jsonl", "".join(json.dumps(row) + "\n" for row in old))
			for _ in range(2):
				session_stats.upsert([{"file": session_stats._ledger_file(other), "fresh": 120, "size": 2, "mtime_ns": 2, "session": "s"}])
			self.assertEqual(sorted(row["fresh"] for row in session_stats._read_rows()), [7, 120])
			self.write("archive/session-stats-2026-01.jsonl", json.dumps(old[1]) + "\n")
			self.write("stats.jsonl", "")
			session_stats.upsert([{"file": session_stats._ledger_file(second), "fresh": 7, "size": 1, "mtime_ns": 1, "session": "t"}])
			self.assertEqual(session_stats._read_rows(), [])


class Sweep(Base):
	def reason(self, newest_first=True):
		old = time.time() - 30 * 86400
		for name in ("a", "b"):
			os.utime(self.write("w/" + name, "x"), (old, old))
		os.utime(os.path.join(self.dir, "w"), (old, old))
		ctx = SimpleNamespace(sizes={})
		with patch.object(work_sweep, "_grace_reason", lambda c, e, newest: None):
			return work_sweep._walk_reason(ctx, [], os.path.join(self.dir, "w"))

	def test_cut_scan_keeps_the_folder(self):
		with patch.object(work_sweep, "WALK_LIMIT", 1):
			self.assertIn("not fully scanned", self.reason() or "")

	def test_unreadable_entry_keeps_the_folder(self):
		real = os.lstat

		def lstat(path, *a, **k):
			if os.path.basename(path) == "b":
				raise PermissionError(path)
			return real(path, *a, **k)

		self.write("w/b", "x")
		with patch.object(work_sweep.os, "lstat", lstat):
			self.assertIn("not fully scanned", self.reason() or "")

	def test_whole_scan_allows_removal(self):
		self.assertIsNone(self.reason())

	@unittest.skipUnless(hasattr(os, "symlink") and os.name != "nt", "needs links")
	def test_file_link_is_not_counted(self):
		self.write("w/a", "xxx")
		os.symlink("a", os.path.join(self.dir, "w", "l"))
		self.assertEqual(work_sweep._scan(os.path.join(self.dir, "w"))[0], 3)


class Optimisations(Base):
	def ctx(self, **st):
		return SimpleNamespace(st=dict(st), now=1000.0, version="2", deferred=0, out_of_time=lambda: False, budget=None, conf={"disabled": ["sweep"], "disk_warn_pct": 50, "disk_warn_gb": 1}, backend=None)

	def test_failed_check_is_not_ownership(self):
		calls = []

		def check(ctx, folder):
			calls.append(1)
			if len(calls) == 1:
				raise OSError("cannot look")
			return "ok"

		ctx = self.ctx()
		with patch.object(so, "FOLDER_ITEMS", ("time-machine",)), patch.dict(so.FOLDER_FUNCS, {"time-machine": (check, None, None)}), \
				patch.object(so, "refuse_reason", lambda *a: None), patch.object(so, "_supported", lambda *a: True), patch.object(so, "_active", lambda *a: True):
			so.run_folder_items(ctx, [self.dir])
			so.run_folder_items(ctx, [self.dir])
		self.assertEqual(so.undo(ctx, dry=True), [])

	def test_changed_tag_is_reported_as_left_alone(self):
		ctx = self.ctx(folders={self.dir: {"cache-tag": {"set": True}}})
		self.write("CACHEDIR.TAG", "someone else's")
		self.assertIn("left alone", " ".join(so.undo(ctx)))

	def test_low_disk_names_only_folders_of_that_volume(self):
		ctx = self.ctx()
		os.makedirs(os.path.join(self.dir, "t", "big"))
		target, real = os.path.join(self.dir, "t"), os.stat

		def stat(path, *a, **k):
			st = real(path, *a, **k)
			return SimpleNamespace(st_dev=st.st_dev + 1, st_mode=st.st_mode) if path == target else st

		with patch.object(so, "targets", lambda: [target]), patch.object(so, "M", SimpleNamespace(PROJECT=self.dir, STATE=self.dir)), \
				patch.object(so, "_platform", lambda: SimpleNamespace(disk_free=lambda p: (0, 100))), patch.object(so.os, "stat", stat):
			text = so.disk_warnings(ctx, scan=True)
		self.assertNotIn("big", text[0])

	def test_session_start_without_disk_warnings_when_off(self):
		asked = []
		conf = {"disabled": ["disk", "sweep"]}
		with patch.object(so, "settings", lambda: conf), patch.object(so, "M", SimpleNamespace()), patch.object(so, "_version", lambda: "2"), patch.object(so, "_read", lambda: {}), patch.object(so, "_write", lambda st: None), \
				patch.object(so, "is_enabled", lambda *a: True), patch.object(so, "targets", lambda: []), \
				patch.object(so, "disk_warnings", lambda *a, **k: asked.append(1) or []):
			line = so.session_line(backend=object())
		self.assertEqual((line, asked), (None, []))


class Todo(Base):
	def open_items(self, text, *args):
		path = self.write("TODO.md", text)
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "todo-open.py"), "--file", path, *args], capture_output=True, text=True, timeout=60)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout

	def test_audit_under_a_heading_and_done_audit_first(self):
		out = self.open_items("### Part\n  AUDIT 2026-01-01: open\n- item\n")
		self.assertEqual(out, "### Part\n- item\n\n")
		self.assertEqual(self.open_items("  AUDIT 2026-01-01: done\n- item\n"), "done: (no title)\n- item\n\n")

	def test_all_prints_the_file_unchanged(self):
		self.assertEqual(self.open_items("- a\n", "--all"), "- a\n")


class Recheck(Base):
	def test_unreadable_copies_registry_keeps_the_folder(self):
		entry = {"agent": "j", "work_dir": self.dir}
		loads = SimpleNamespace(load_json=lambda *a: ("unreadable", None, "denied"))
		master = SimpleNamespace(read_procs=lambda: [entry], _job_key=str, GUARD=os.path.join(self.dir, "lock"), lock_ex=lambda f: None,
		                         proc_table_snapshot=contextlib.nullcontext, PC=SimpleNamespace(state_files=lambda: loads),
		                         job_folder=lambda name: self.dir)

		def remove(path, guard=None, **k):
			with guard() as line:
				return line or "removed"

		master.remove_work_dir = remove
		ctx = SimpleNamespace(copies={}, copies_mod=SimpleNamespace(registry_path=lambda: "r"), audit=SimpleNamespace(protect=lambda p: None))
		with patch.object(work_sweep, "M", master), patch.object(work_sweep, "Context", lambda **k: ctx), \
				patch.object(work_sweep, "_related", lambda *a: [entry]), patch.object(work_sweep, "_agent_reason", lambda *a: (True, "")), \
				patch.object(work_sweep, "_agent_state", lambda e: "DONE"), patch.object(work_sweep, "_live_reason", lambda *a: None):
			out = work_sweep._remove_if_finished("j", self.dir)
		self.assertIn("copies registry", out)


if __name__ == "__main__":
	unittest.main()
