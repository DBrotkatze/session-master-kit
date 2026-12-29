#!/usr/bin/env python3
"""Upkeep loses nothing: a record that cannot be read keeps its folder, a redirected state folder is not emptied, an archived report is not
replaced, a rewrite that fails leaves no second archive rows, a log is cut only when it is the copied one, and the collectors of facts, disk
use and reminders go on after a passing fault. Usage: python3 -I tests/default/test-kit-upkeep-faults.py [KIT_ROOT]"""
import contextlib
import gzip
import io
import json
import math
import os
import re
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402
kit_loader.install()
from smk.base import flat, platform_compat as PC  # noqa: E402
flat.KL, flat.KIT = kit_loader, KIT
from smk.upkeep import agent_completion, archiver, backup_index, disk_use, facts, maintenance_files, nudges, recurring_nudges, side_cleanup  # noqa: E402
POSIX = os.name == "posix"


class Case(unittest.TestCase):
	"""A temporary folder per test."""

	def setUp(self):
		"""Make the folder."""
		self.tmp = os.path.realpath(tkit.temp_dir("kit-upkeep-"))

	def path(self, *parts):
		"""A path in the folder of the test."""
		return os.path.join(self.tmp, *parts)

	def quiet(self, fn, *args):
		"""Run FN and return (result, what it wrote to stderr)."""
		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			result = fn(*args)
		return result, err.getvalue()


class Files(Case):
	"""Removal of folders and rotation of logs."""

	def setUp(self):
		"""Give the module the master functions it uses."""
		super().setUp()
		from smk.session import processes
		master = SimpleNamespace(PC=PC, owner_state=processes.owner_state, STATE=self.path("state"), AFTER_LOG=self.path("after.log"),
		                         _submod=lambda name: SimpleNamespace(copies_dir=lambda: self.path("copies")))
		old = patch.object(maintenance_files, "M", master)
		old.start()
		self.addCleanup(old.stop)

	def test_a_record_that_cannot_be_read_keeps_the_folder(self):
		"""Damaged, empty and unreadable records count as alive; one of an ended process does not."""
		for name in ("a.pid", "b.pid.json", "c.lease"):
			for text in ("", "{", "[]", "{}"):
				path = tkit.write(self.path("job", name), text)
				self.assertTrue(maintenance_files._record_alive(path), (name, text))
			with patch("builtins.open", side_effect=PermissionError("no access")):
				self.assertTrue(maintenance_files._record_alive(path), name)
		gone = {"pid": 2 ** 22 + 1, "lstart": "Mon Jan  1 00:00:00 2001"}
		self.assertFalse(maintenance_files._record_alive(tkit.write(self.path("job", "d.lease"), json.dumps(gone))))
		self.assertFalse(maintenance_files._record_alive(tkit.write(self.path("job", "e.pid"), str(gone["pid"]))))

	def test_a_busy_writer_does_not_hold_the_copy(self):
		"""The copy of a log ends although each written block makes the log longer."""
		log = tkit.write(self.path("a.log"), "x" * 1000)
		blocks = []

		class Growing:
			"""A target that adds to the source with every block."""
			def __enter__(self):
				return self

			def __exit__(self, *_):
				return False

			def write(self, data):
				blocks.append(data)
				if len(blocks) > 50:
					raise AssertionError("the copy follows the writer without an end")
				with open(log, "a", encoding="utf-8") as f:
					f.write("y" * 1000)
		with patch.object(maintenance_files.gzip, "open", lambda *a: Growing()), patch.object(maintenance_files, "SETTLE_S", 0), \
		     patch.object(maintenance_files, "BUSY_S", 0):
			self.assertIsNone(maintenance_files._copy_settled(log, self.path("out.gz")))

	@unittest.skipUnless(POSIX, "logs are cut in place only on POSIX")
	def test_a_new_log_of_the_same_name_is_not_cut(self):
		"""A log which its writer replaced during the rotation keeps its lines."""
		log = tkit.write(self.path("a.log"), "old\n" * 100)
		shift = maintenance_files._shift

		def replaced(path, keep):
			"""The writer starts a new file just before the cut."""
			os.replace(tkit.write(self.path("new"), "new line\n"), path)
			shift(path, keep)
		with patch.object(maintenance_files, "SETTLE_S", 0.01), patch.object(maintenance_files, "_shift", replaced):
			maintenance_files._rotate(log, 3)
		self.assertIn("new line", tkit.read(log))
		with gzip.open(log + ".1.gz", "rt") as f:
			self.assertEqual(f.read(), "old\n" * 100)

	def test_an_interrupted_rotation_is_finished_without_a_new_log(self):
		"""Windows: only NAME.rotating is left; the next run archives it."""
		log = self.path("state", "plugins", "p", "plugin.log")
		tkit.write(log + ".rotating", "left\n")
		with patch.object(maintenance_files.M, "PC", SimpleNamespace(**dict(vars(PC), is_windows=lambda: True))), \
		     patch.object(maintenance_files.perf, "prune", return_value=[]):
			maintenance_files.part_logs({}, False, time.time())
		with gzip.open(log + ".1.gz", "rt") as f:
			self.assertEqual(f.read(), "left\n")
		self.assertFalse(os.path.exists(log + ".rotating"))

	def test_no_folder_is_read_after_the_time_limit(self):
		"""The size of unknown work folders is not counted on after the deadline."""
		for n in range(3):
			tkit.write(self.path("work", "job%d" % n, "f"), "x")
		master = maintenance_files.M
		master._work_roots, master.PROCS = lambda: [self.path("work")], self.path("none")
		master._submod = lambda name: SimpleNamespace(read_registry=dict)
		walks, walk = [], os.walk
		with patch.object(maintenance_files.os, "walk", lambda top: walks.append(top) or walk(top)):
			line = maintenance_files._unknown_work_dirs(time.monotonic() - 1)
			self.assertIn("more than", line)
			self.assertEqual(walks, [])
			self.assertNotIn("more than", maintenance_files._unknown_work_dirs(time.monotonic() + 60))
		self.assertEqual(len(walks), 3)


class Archive(Case):
	"""Status files, statistics and the state folder of older kits."""

	def test_a_redirected_state_folder_stays(self):
		"""KIT/.state which is a Windows junction leads to files that are not the kit's."""
		kit = self.path("proj", "session-master-kit")
		note = tkit.write(os.path.join(kit, ".state", "letter.txt"), "mine")
		with patch.object(side_cleanup.os.path, "isjunction", lambda p: str(p).endswith(".state")), \
		     patch.object(side_cleanup._KL, "kit_state", lambda kit: self.path("new")):
			self.assertEqual(side_cleanup.move_kit_state(kit, self.path("state")), [])
		self.assertEqual(tkit.read(note), "mine")

	def archive(self, dry=False):
		"""Run the archive of status files and briefs."""
		master = SimpleNamespace(status_dirs=lambda: [("home", self.path("status"))], briefs_dirs=lambda: [("home", self.path("briefs"))],
		                         keep_match=lambda *a: False)
		with patch.object(archiver, "M", master, create=True):
			return self.quiet(archiver._archive_files, None, dry)

	def test_a_second_report_of_the_same_name_replaces_nothing(self):
		"""A job name used again in the same month: the archived report and brief stay as they are, and so do the new ones."""
		for turn in ("first", "second"):
			tkit.write(self.path("status", "job.md"), turn + "\nSTATUS: DONE\n")
			tkit.write(self.path("briefs", "job.md"), turn)
			if turn == "second":
				self.assertEqual(self.archive(True)[0]["archived"], 0)
			result, said = self.archive()
		month = time.strftime("%Y-%m")
		self.assertEqual(result["archived"], 0)
		self.assertIn("is there already", said)
		for folder in ("status", "briefs"):
			self.assertTrue(tkit.read(self.path(folder, "archive", month, "job.md")).startswith("first"), folder)
			self.assertTrue(tkit.read(self.path(folder, "job.md")).startswith("second"), folder)

	def test_a_failed_rewrite_archives_no_row_twice(self):
		"""The rows of statistics and of the registry are in the archive once, also after a rewrite that failed."""
		stats = tkit.write(self.path("session-stats.jsonl"), json.dumps({"start": "2026-01-15T10:00", "file": "a", "requests": 1}) + "\n")
		earlier = tkit.write(self.path("archive", "session-stats-2026-01.jsonl"), '{"file": "z"}\n')
		procs = [{"pid": 1, "ended": "2026-01-15T10:00"}]
		master = SimpleNamespace(STATE=self.tmp, PC=PC, P=SimpleNamespace(DEFAULT_PROVIDER="x"), read_procs=lambda: list(procs),
		                         _submod=lambda name: SimpleNamespace(read_registry=dict), write_procs=lambda rows: None)
		failure = OSError("disk full")
		with patch.object(archiver, "M", master, create=True):
			with patch.object(archiver, "_atomic_write_lines", side_effect=failure), self.assertRaises(OSError):
				archiver._archive_stats_locked(None)
			archiver._archive_stats_locked(None)
			with patch.object(master, "write_procs", side_effect=failure), self.assertRaises(OSError):
				archiver._archive_procs(None)
			archiver._archive_procs(None)
		self.assertEqual([json.loads(line)["file"] for line in tkit.read(earlier).splitlines()], ["z", "a"])
		self.assertEqual(len(tkit.read(self.path("archive", "procs-2026-01.jsonl")).splitlines()), 1)
		self.assertEqual(json.loads(tkit.read(stats))["kind"], "archive_rollup")

	def test_an_interruption_after_the_rewrite_keeps_the_archived_rows(self):
		"""The live file is replaced already: the archive holds the only copy of the rows, whatever stops the run then."""
		live = {"session-stats": tkit.write(self.path("session-stats.jsonl"), json.dumps({"start": "2026-01-15T10:00", "file": "a", "requests": 1}) + "\n"),
		        "procs": tkit.write(self.path("procs.json"), json.dumps([{"pid": 1, "ended": "2026-01-15T10:00", "file": "a"}]))}
		master = SimpleNamespace(STATE=self.tmp, PC=PC, P=SimpleNamespace(DEFAULT_PROVIDER="x"), read_procs=lambda: json.loads(tkit.read(live["procs"])),
		                         _submod=lambda name: SimpleNamespace(read_registry=dict))
		rewrite = archiver._atomic_write_lines

		def cut(write):
			"""WRITE, and then the user's Ctrl-C."""
			def run(*args):
				write(*args)
				raise KeyboardInterrupt
			return run

		master.write_procs = cut(lambda rows: PC.state_files().write_json(live["procs"], rows))
		with patch.object(archiver, "M", master, create=True), patch.object(archiver, "_atomic_write_lines", cut(rewrite)):
			for name, archive in (("session-stats", archiver._archive_stats_locked), ("procs", archiver._archive_procs)):
				with self.subTest(name=name), self.assertRaises(KeyboardInterrupt):
					archive(None)
				self.assertNotIn('"file": "a"', tkit.read(live[name]), name)
				self.assertEqual(json.loads(tkit.read(self.path("archive", name + "-2026-01.jsonl")))["file"], "a")


class Collectors(Case):
	"""Facts, disk use, reminders and the other daily looks."""

	def test_a_status_file_that_goes_away(self):
		"""A status file removed between the two looks ends nothing."""
		path = tkit.write(self.path("a.md"), "STATUS: DONE\n")
		from smk.agents import status_files
		with patch.object(status_files, "status_abspath", return_value=path), \
		     patch.object(agent_completion.os.path, "isfile", side_effect=lambda p: os.remove(p) is None):
			self.assertIsNone(agent_completion.reason({"added": "2026-01-01T00:00"}, [], set(), time.time()))

	def test_one_lost_entry_does_not_lose_the_folder(self):
		"""An entry removed during the listing costs only itself, and the folder is read again next time."""
		for n in range(3):
			tkit.write(self.path("job", "sub%d" % n, "file"), "x" * 5000)
			tkit.write(self.path("job", "f%d" % n), "x" * 5000)
		size = disk_use._size

		def lost(entry):
			"""f1 is gone when it is looked at."""
			if entry.name == "f1":
				raise FileNotFoundError(entry.path)
			return size(entry)
		now, table = time.time() + 10 ** 6, {}
		with patch.object(disk_use, "_size", lost):
			part = disk_use.folder_bytes(self.path("job"), {}, table, now)
		whole = disk_use.folder_bytes(self.path("job"), {}, {}, now)
		self.assertEqual(part * 6, whole * 5)
		self.assertEqual(disk_use.folder_bytes(self.path("job"), table, {}, now), whole)

	def test_a_junction_is_no_folder_of_the_kit(self):
		"""Windows: a junction in .smk is not measured."""
		os.makedirs(self.path("real"))
		os.makedirs(self.path("linked"))
		with patch.object(disk_use.os.path, "isjunction", lambda p: str(p).endswith("linked")):
			self.assertEqual([e.name for e in disk_use._children(self.tmp)], ["real"])

	def test_a_session_archived_while_it_ran(self):
		"""The last day of a session whose row went into the archive early is reported once the session is over."""
		from smk.usage import context_tuning
		now = 1767355200.0	# 2026-01-02 12:00 UTC
		row = {"file": "a", "start": "2026-01-02T01:00", "requests": 1}
		tkit.write(self.path("archive", "session-stats-2026-01.jsonl"), json.dumps(row) + "\n")
		tkit.write(self.path("session-stats.jsonl"), "")
		seen = facts._empty(self.path("ledger"))
		days = []
		with patch.object(context_tuning, "row_end", return_value=now - 3600):
			for at in (now, now + facts.QUIET, now + 86400):
				places = {}
				days += [f["day"] for _, f in facts._sessions(self.tmp, at, seen, places)]
				due = places.pop("due", seen.get("due", math.inf))
				seen["places"].update(places)
				seen.update(day=facts._day(at), due=due)
				if at == now:
					self.assertEqual(due, now - 3600 + facts.QUIET)
		self.assertEqual(days, ["2026-01-02"])

	def test_a_source_that_could_not_be_read_is_read_again(self):
		"""A read error asks for another look, a damaged row does not."""
		seen = facts._empty(self.path("ledger"))
		for error, again in ((PermissionError("busy"), True), (ValueError("bad"), False)):
			with patch.object(facts, "_plain", side_effect=error):
				_, places = self.quiet(facts.gather, self.tmp, 1000.0, seen)[0]
			self.assertEqual(places.get("fresh", math.inf) <= 1000.0, again)

	def test_two_reminders_of_one_id(self):
		"""An edited reminder and a second entry of its id with other fields: the first one counts, the reader names the second."""
		config = {"task_loop": {"recurring": [{"id": "a", "title": "A", "text": "x", "every_hours": 2}, {"id": "a", "title": "A", "text": "x", "window": "03:00-04:00"},
		                                      {"id": "b", "title": "B", "text": "y", "every_hours": 3}]}}
		self.assertTrue(all(recurring_nudges._entry(e, i)[0] for i, e in enumerate(config["task_loop"]["recurring"])))
		done = nudges.effective_config(config, {"task_loop_nudges": {"task:a": {"seconds": 3600}}})
		self.assertEqual([e.get("every_hours") for e in done["task_loop"]["recurring"]], [1.0, None, 3])

	def test_a_warning_comes_back_when_its_entry_breaks_again(self):
		"""Broken, repaired, broken: two warnings, although nothing else is saved in between."""
		state, said = {}, []

		def write(st):
			"""Keep the state as the file would."""
			state.clear()
			state.update(json.loads(json.dumps(st)))
			return True
		for turn, warnings in enumerate((["bad"], ["bad"], [], ["bad"])):
			with patch.object(recurring_nudges, "settings", return_value=([], warnings)), patch.object(recurring_nudges, "_read_state", lambda: json.loads(json.dumps(state))), \
			     patch.object(recurring_nudges, "_write_state", write), \
			     patch.object(recurring_nudges, "M", SimpleNamespace(current_fence_token=lambda: 1), create=True):
				said.append(len(recurring_nudges.run_due(1000.0 + turn)[0]))
		self.assertEqual(said, [1, 0, 0, 1])

	def test_exclusions_of_other_folders_do_not_count(self):
		"""Sublime and JetBrains: only an exclusion of this folder's .smk counts, and odd values are no error."""
		def sublime(*rows):
			tkit.write(self.path("p.sublime-project"), json.dumps({"folders": list(rows)}))
			return backup_index._sublime(self.tmp, ["p.sublime-project"])

		def jetbrains(url):
			tkit.write(self.path("p.iml"), '<excludeFolder url="%s" />' % url)
			return backup_index._jetbrains(self.tmp, ["p.iml"])
		self.assertTrue(sublime({"path": ".", "folder_exclude_patterns": [".smk"]}))
		self.assertTrue(sublime({"path": "..", "folder_exclude_patterns": [".smk"]}, {"path": "sub"}))
		self.assertFalse(sublime({"path": "."}, {"path": "../other", "folder_exclude_patterns": [".smk"]}))
		self.assertFalse(sublime({"path": ".", "folder_exclude_patterns": 5}))
		self.assertTrue(jetbrains("file://$MODULE_DIR$/.smk"))
		self.assertTrue(jetbrains("file://" + ("" if self.tmp.startswith("/") else "/") + self.tmp.replace(os.sep, "/") + "/.smk/"))
		self.assertFalse(jetbrains("file://$MODULE_DIR$/nested/.smk"))


if __name__ == "__main__":
	unittest.main()
