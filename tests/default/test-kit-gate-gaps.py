#!/usr/bin/env python3
"""A pass needs a review that found its planted faults, and a question closed without an answer frees no task that waits for a
yes. Temp folders only.
Usage: python3 -I test-kit-gate-gaps.py [KIT_ROOT]"""
import json
import os
import re
import sys
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, ENV, PROJ, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
os.environ.update(ENV)
KIT_MASTER = tkit.load_path("kit_master", os.path.join(PROJ, "session-master-kit", "master.py"))	# the kit in this process
from smk.upkeep import batch_review, batch_run  # noqa: E402
from smk.base.errors import KitError  # noqa: E402


class Pass(BatchCase):
	"""`batch passed` after `batch review --done`."""
	def setUp(self):
		"""A joined batch of two changes with the review on."""
		super().setUp()
		self.config(review=True)
		for job in ("a", "b"):
			self.change(job, job + ".py", None, "X = 1\n")
			self.addCleanup(lambda path=os.path.join(PROJ, job + ".py"): os.path.exists(path) and os.remove(path))
		self.ok("batch", "start", "--now")
		self.ok("batch", "run", "1")

	def done(self, *counts):
		out = self.ok("batch", "review", "1", "--done", *counts)
		self.reviewed()
		return out

	def refused(self, *words):
		out = self.fail_with("batch", "passed", "1")
		for word in words:
			self.assertIn(word, out)
		self.assertEqual(self.batches()["1"]["state"], "joined")

	def test_no_planted_fault_is_no_pass(self):
		self.assertIn("no fault planted", self.fail_with("batch", "review", "1", "--done", "a=0/0", "b=2/2"))
		self.refused("no review recorded")

	def test_missed_faults_are_no_pass(self):
		self.done("a=2/0", "b=1/1")
		self.refused("a: 2 planted faults not caught", "--accept")

	def test_one_miss_still_open(self):
		self.done("a=3/1", "b=1/1", "--accept", "a=dropped close | no file is held (tests/test-a.py)")
		self.refused("a: 1 planted fault not caught")

	def test_all_caught(self):
		self.done("a=2/2", "b=1/1")
		self.ok("batch", "passed", "1")

	def test_every_miss_accepted(self):
		self.done("a=3/1", "b=1/1", "--accept", "a=dropped close | no file is held (tests/test-a.py)", "--accept", "a=x > y | same result, see test_calc")
		self.ok("batch", "passed", "1")
		self.assertEqual(len(self.batches()["1"]["accepted"]["a"]), 2)

	def test_repeated_review_replaces_the_weak_one(self):
		self.done("a=1/0", "b=1/1")
		self.done("a=1/1")
		self.ok("batch", "passed", "1")

	def test_review_off(self):
		self.config(review=False)
		self.ok("batch", "passed", "1")

	def test_bad_accept_is_refused(self):
		for extra in (["a=no reason"], ["a= | why"], ["a=what | "], ["zz=what | why"], ["b=what | why"], ["a=1 | x", "--accept", "a=2 | y"]):
			self.fail_with("batch", "review", "1", "--done", "a=2/1", "b=1/1", "--accept", *extra)
		self.fail_with("batch", "review", "1", "--done", "a=2/0", "b=1/1", "--accept", "a=1 | x", "--accept", "a=1 | y")
		self.fail_with("batch", "review", "1", "--done", "--accept", "a=what | why")
		self.fail_with("batch", "review", "1", "--done", "a=2/1", "--accept")

	def test_record_of_an_earlier_kit_stays_valid(self):
		self.done("a=2/0", "b=1/1")
		from batch_fixture import STATE
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		del data["batches"]["1"]["accepted"]	# as written before misses were recorded
		tkit.write(path, json.dumps(data))
		self.ok("batch", "passed", "1")


class Compacted(unittest.TestCase):
	"""A review record that says the review does not count."""
	def test_passed_asks_the_review_records(self):
		record = {"project": "home", "counts": {"a": [1, 1]}, "accepted": {"a": []}, "changes": [{"job": "a", "applied": True}]}
		refusal = lambda number, jobs: "a: overrun (compacted)" if (number, jobs) == ("1", ["a"]) else ""
		with mock.patch.object(batch_review.review_run, "refusal", side_effect=refusal) as asked:
			self.assertEqual(batch_review.blockers("1", record), ["a: overrun (compacted)"])
			asked.side_effect = lambda number, jobs: ""
			self.assertEqual(batch_review.blockers("1", record), [])


class Closed(BatchCase):
	"""A question the master asked, closed without an answer of the author."""
	def setUp(self):
		"""Two tasks: one blocked on a question, one independent."""
		super().setUp()
		self.ok("t-add", "--title", "scope", "Add it after a yes")
		self.ok("t-add", "--title", "other", "Independent work")
		self.ok("q-add", "--title", "Add it?", "--topic", "SMK", "--new-topic", "Add it? (a) yes (b) no")
		self.ok("t-block", "1", "--on", "Q1", "waits for a yes")

	def modules(self):
		"""The replay and the one place that decides, with the ledger's host loaded."""
		KIT_MASTER._submod("ledger")
		from smk.ledger import item_facts, replay
		return replay, item_facts.unanswered

	def blocked(self, number=1):
		row = re.search(r"(?ms)^### T%d .*?(?=^### |\Z)" % number, self.ok("t-list", "--full"))
		return "Blocked by:" in row[0]

	def condition(self, ref):
		"""The verdict of the queue condition REF, as a job waiting on it sees it."""
		from smk.jobqueue import starts
		from smk.session import home
		return starts.condition(ref, {"id": 1, "start": {"passed": {}, "when": [ref]}}, starts.Facts({"jobs": []}))

	def assert_held(self, out):
		self.assertIn("T1 stays blocked", out)
		self.assertIn("Q1 was closed without an answer", out)
		self.assertTrue(self.blocked())
		self.assertFalse(self.blocked(2))

	def test_q_done_keeps_the_task_blocked(self):
		self.assert_held(self.ok("q-done", "1", "not needed"))
		self.assertIn("closed without an answer", self.ok("t-list", "--full"))

	def test_q_done_without_a_reason(self):
		self.assert_held(self.ok("q-done", "1"))

	def test_the_archive_keeps_the_task_blocked(self):
		self.ok("q-done", "1")
		self.ok("archive-state", "--only", "ledger", "--older-than", "0")
		self.assertTrue(self.blocked())
		self.ok("t-set", "1", "--after", "none")
		self.assertIn("archived", self.ok("archive-state", "--only", "ledger", "--older-than", "0"))
		self.assertFalse(self.blocked())

	def test_the_archive_keeps_the_questions_that_replaced_it(self):
		for n in (1, 2):
			self.ok("q-add", "--title", "Really add it?", "--topic", "SMK", "--supersedes", str(n), "Add it now? (a) yes (b) no")
		self.ok("q-done", "3")
		self.assertTrue(self.blocked())
		self.ok("archive-state", "--only", "ledger", "--older-than", "0")
		self.assertTrue(self.blocked())

	def test_block_on_an_already_closed_question(self):
		self.ok("q-done", "1")
		self.ok("t-block", "2", "--on", "Q1")
		self.assertTrue(self.blocked(2))

	def test_answer_frees(self):
		self.ok("q-answer", "1", "(a) yes")
		self.assertFalse(self.blocked())

	def test_closed_after_the_answer_stays_free(self):
		self.ok("q-answer", "1", "(a) yes")
		self.ok("q-handled", "1")
		self.ok("q-done", "1", "acted on")
		self.assertFalse(self.blocked())

	def test_the_master_drops_the_wait(self):
		self.ok("q-done", "1")
		self.ok("t-set", "1", "--after", "none")
		self.assertFalse(self.blocked())

	def test_an_answer_after_a_reopen_frees(self):
		self.ok("q-done", "1")
		self.ok("q-reopen", "1", "Add it after all? (a) yes (b) no")
		self.assertTrue(self.blocked())
		self.ok("q-answer", "1", "(a)")
		self.assertFalse(self.blocked())

	def test_queue_condition(self):
		"""A queued job waiting on the question does not start; after an answer it does."""
		self.assertEqual(self.condition("Q1")[0], "wait")
		self.ok("q-done", "1", "dropped")
		for ref in ("Q1", "Q1=a"):
			self.assertEqual(self.condition(ref), ("never", "Q1 was closed without an answer"), ref)

	def test_queue_condition_after_an_answer(self):
		self.ok("q-answer", "1", "(a)")
		self.assertEqual((self.condition("Q1")[0], self.condition("Q1=a")[0]), ("ok", "ok"))

	def test_a_question_the_author_asked_frees_when_closed(self):
		"""Nothing waits for a yes: the author asked, the master replied."""
		replay, unanswered = self.modules()
		events = [{"kind": "q", "id": 7, "event": "ask", "text": "why?"}, {"kind": "q", "id": 7, "event": "reply", "text": "because"},
		          {"kind": "q", "id": 7, "event": "close"}]
		self.assertFalse(unanswered(replay.question_threads(events), 7))
		events[1]["ask"] = True
		self.assertTrue(unanswered(replay.question_threads(events), 7))

	def test_superseded(self):
		replay, unanswered = self.modules()
		events = [{"kind": "q", "id": 1, "event": "add", "text": "old?"}, {"kind": "q", "id": 2, "event": "add", "text": "new?"},
		          {"kind": "q", "id": 1, "event": "superseded", "by": 2}]
		self.assertTrue(unanswered(replay.question_threads(events), 1))
		events.append({"kind": "q", "id": 2, "event": "answer", "text": "(a)", "answer_id": "x"})
		self.assertFalse(unanswered(replay.question_threads(events), 1))
		events[-1] = {"kind": "q", "id": 2, "event": "close"}
		self.assertTrue(unanswered(replay.question_threads(events), 1))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
