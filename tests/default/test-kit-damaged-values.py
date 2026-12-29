#!/usr/bin/env python3
"""Values at the edge which a record, a report, a brief or a patch can hold: times behind the last year, numbers of thousands of digits, lists
of other things than numbers, an empty answer, names that look like files, several new sections of a change log.
Usage: python3 -I test-kit-damaged-values.py"""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

tkit.load("master")._submod("ledger")
from smk.agents import prompt_order, results, state  # noqa: E402
from smk.base import timefmt  # noqa: E402
from smk.cli import options  # noqa: E402
from smk.copies import patches  # noqa: E402
from smk.install import installer  # noqa: E402
from smk.ledger import seen, similar  # noqa: E402
from smk.readers import base as readers  # noqa: E402
from smk.upkeep import batch_review  # noqa: E402
from smk.usage import provider_quota, session_roles  # noqa: E402


class Values(unittest.TestCase):
	def test_reset_times_behind_the_last_year(self):
		for text in ("1e308", "9999-12-31T23:59:59-10:00", "9" * 400):
			self.assertIsNone(provider_quota._parse_iso_epoch(text), text)
			self.assertFalse(provider_quota._usable({"remaining_pct": 5, "resets_at": text}), text)
		for text in ("", "2026-01-26T10:00:00+00:00", "1.7e9", "1767323045", "next week"):
			self.assertTrue(provider_quota._usable({"remaining_pct": 5, "resets_at": text}), text)

	def test_a_place_of_thousands_of_digits(self):
		self.assertIsNone(readers.unpack_sites("9" * 4400 + ":a"))
		self.assertEqual(readers.unpack_sites("12:a;13:b,c"), [(12, "a"), (13, "b,c")])

	def test_shown_messages_that_are_no_numbers(self):
		with tempfile.TemporaryDirectory() as folder, mock.patch.object(seen, "_path", lambda: os.path.join(folder, "shown.json")):
			Path(seen._path()).write_text(json.dumps({"baseline": {}, "sessions": {"7": {"1": [{}], "2": ["5"], "3": [True], "4": [3]}}}))
			seen.mark({n: [1] for n in "1234"}, 7)
			self.assertEqual(seen._load()["sessions"]["7"], {"1": [1], "2": [1], "3": [1], "4": [1, 3]})

	def test_a_choice_without_words(self):
		self.assertEqual(options.answer_choices("Which? (a) x (b)    "), 1)
		self.assertEqual(options.labelled_options("(a)  (b) ok"), {"b": "ok"})

	def test_punctuation_is_no_answer(self):
		self.assertEqual(options.labelled_options("Start? (a) Yes (b) !"), {"a": "Yes"})
		self.assertEqual(options.labelled_options("Save? (a) Yes (b) ; explain"), {"a": "Yes"})
		self.assertEqual(options.answer_choices("Proceed? (a) Yes (b) Other!"), 1)

	def test_a_damaged_list_of_older_masters(self):
		with tempfile.TemporaryDirectory() as folder:
			Path(folder, "master.json").write_text(json.dumps({"session_id": "current", "previous": 7}))
			self.assertIn("current", session_roles.usage_index(folder, [])["masters"])

	def test_a_similarity_row_with_no_number_as_revision(self):
		with tempfile.TemporaryDirectory() as folder, mock.patch.object(similar, "_path", lambda: os.path.join(folder, "similar.json")):
			Path(similar._path()).write_text(json.dumps({"1": {"revision": None}, "2": {"revision": "2"}, "3": {"revision": 3}}))
			self.assertEqual(list(similar.load()), ["3"])

	def test_the_end_of_a_worker_in_seconds(self):
		"""The launcher writes the end as a number: a job that ran beside the ended one does not continue it."""
		now = 1794136943.0
		for ended in (now, timefmt.format_local(now)):
			for began, want in ((now - 4860, False), (now + 60, True)):
				entry = {"agent": "t5-fix", "tasks": [5], "added": timefmt.format_local(now - 7200), "worker_exit": ended}
				other = {"agent": "t5-fix2", "tasks": [5], "added": timefmt.format_local(began)}
				self.assertIs(state.continued_by_name(entry, other, set()), want, (ended, want))

	def test_a_report_without_questions(self):
		self.assertFalse(results._heading_text("QUESTIONS:\nGATE: FAIL\nSTATUS: DONE\n", "QUESTIONS"))
		self.assertTrue(results._heading_text("QUESTIONS:\nnone\nGATE: FAIL\n", "QUESTIONS"))

	def test_work_folders_named_like_files(self):
		for name, refused in (("b.py.-1/x", True), ("z.md#suffix/x", True), ("briefs.py", False), ("guide.md#part", False), ("guide.md. Then", False)):
			self.assertEqual("a work folder" in prompt_order.check("See .smk/agents/%s\nRead docs/rules.md first.\n" % name)[0], refused, name)

	def test_evidence_in_a_file_with_a_name_of_one_letter(self):
		for text, want in (("no file, see y.l", True), ("x.py", True), ("e.g. nothing", False), ("i.e. nothing", False)):
			self.assertEqual(bool(batch_review._EVIDENCE.search(text)), want, text)

	def test_several_new_sections_keep_their_order(self):
		data, new = b"# Log\n\n## 1.0\n\n- one\n", [b"# Log\n", b"\n", b"## 3.0\n", b"\n", b"- three\n", b"\n", b"## 2.0\n", b"\n", b"- two\n", b"\n"]
		self.assertEqual(patches._add_under_headings(data, [(1, new[:2], new)]),
		                 b"# Log\n\n## 3.0\n\n- three\n\n## 2.0\n\n- two\n\n## 1.0\n\n- one\n")

	def test_a_state_folder_with_a_percent_sign(self):
		with tempfile.TemporaryDirectory() as top:
			folder = os.path.join(top, "100% done")
			os.mkdir(folder)
			record = os.path.join(folder, "rag-index-watch.json")
			Path(record).write_text(json.dumps({"pid": 42, "generation": 1, "every": 7}))
			for after, said in ((42, " stop, then start at"), (None, " start at")):
				Path(record).write_text(json.dumps({"pid": 42, "generation": 1, "every": 7}))

				def start(*_a, **_k):
					Path(record).write_text(json.dumps({"pid": after, "generation": 1, "every": 7}))
					return SimpleNamespace(returncode=1, stdout="failed")
				with mock.patch.object(installer.PC, "pid_alive", side_effect=lambda pid: pid == 42), mock.patch.object(installer.subprocess, "run", side_effect=start), \
				     redirect_stdout(io.StringIO()) as printed:
					installer._restart_watcher(top, os.path.join(top, "kit"), [folder], False)
				self.assertIn("100% done", printed.getvalue())
				self.assertIn(said + " the home project", printed.getvalue())


if __name__ == "__main__":
	unittest.main()
