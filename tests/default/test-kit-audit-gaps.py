#!/usr/bin/env python3
"""Gaps a rule audit showed: review counts and verdicts, the id of a sub-agent per host, approvals in start conditions, wrong
refusals of the write guard, the evidence at the end of a job. Temp folders only.
Usage: python3 -I tests/default/test-kit-audit-gaps.py [KIT_ROOT]"""
import json
import os
from pathlib import Path
import re
import sys
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SOURCE = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
PROJECT = tkit.temp_project()
HOME = Path(PROJECT.proj).resolve()
WORK = HOME / ".smk" / "agents" / "job"
WORK.mkdir(parents=True)
KIT = Path(tkit.copy_kit(HOME / "session-master-kit", SOURCE / "session-master-kit"))
os.environ.update(PROJECT.env, SESSION_MASTER_SERVER="off", SESSION_MASTER_WORK=str(WORK))
os.environ.pop("SESSION_MASTER_WORK_ZONE", None)
MASTER = tkit.load_path("audit_master", KIT / "master.py")

from smk.agents import results, review_run  # noqa: E402
from smk.jobqueue import starts  # noqa: E402
from smk.providers import protocol  # noqa: E402
from smk.upkeep import batch_review  # noqa: E402
from smk.base.errors import KitError  # noqa: E402


class Review(unittest.TestCase):
	"""The record of a batch review."""
	def refused(self, *words):
		with self.assertRaises(KitError):
			batch_review._arguments(list(words))

	def test_counts(self):
		self.refused("a=0/0")
		self.refused("a=1/1", "a=2/2")
		self.assertEqual(batch_review._arguments(["a=2/2"])[0], {"a": [2, 2]})

	def test_dismissed_miss_needs_evidence(self):
		self.refused("a=2/1", "--accept", "a=dropped check | no time")
		given = batch_review._arguments(["a=2/1", "--accept", "a=dropped check | covered by tests/test-x.py"])
		self.assertEqual(len(given[1]["a"]), 1)

	def test_no_fault_line_does_not_count_beside_a_failed_review(self):
		faults = WORK / "faults.md"
		faults.write_text(review_run.FAULTS_HEADER + "- no fault so far (read a.py)\n", encoding="utf-8")
		self.assertNotEqual(review_run.verdict(("clean", ""), "GATE: FAIL\n", faults)[0], "ok")
		self.assertEqual(review_run.verdict(("clean", ""), "GATE: PASS\n", faults)[0], "ok")

	def test_a_pass_needs_the_verdict_of_another_job(self):
		self.assertEqual(review_run.unproven("7", ["a"]), ["a"])
		review_run.record({"batch": "7", "changes": ["a"], "job": "a", "verdict": "ok", "why": ""})
		self.assertEqual(review_run.unproven("7", ["a"]), ["a"], "the coder's own review")
		review_run.record({"batch": "7", "changes": ["a"], "job": "reader", "verdict": "ok", "why": ""})
		self.assertEqual(review_run.unproven("7", ["a"]), [])
		(WORK / "report.md").write_text("GATE: FAIL\n", encoding="utf-8")
		(WORK / "faults.md").write_text("a.py:1 | wrong\n", encoding="utf-8")
		review_run.settle(job="later", run="1", brief="JOINT REVIEW: batch 7; changes: a\n", work=WORK, tasks=[], provider="p", model="m",
		                  overrun=("clean", ""), status_path="", queue=None)
		self.assertEqual(review_run.unproven("7", ["a"]), ["a"], "a later GATE: FAIL")


class Identity(unittest.TestCase):
	"""Each host's payload: the master and a child are told apart by agent_id."""
	def agent_id(self, data):
		return protocol.normalize_hook_payload(data)[1].get("agent_id") or ""

	def test_claude_and_codex(self):
		base = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}
		self.assertEqual(self.agent_id(base), "")
		self.assertEqual(self.agent_id(dict(base, agent_id="child1")), "child1")

	def test_antigravity(self):
		base = {"conversationId": "c1", "rootConversationId": "c1", "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}
		self.assertEqual(self.agent_id(base), "")
		self.assertEqual(self.agent_id(dict(base, conversationId="c2")), "c2")

	def test_shell_alias_has_a_matcher(self):
		for name in ("antigravity", "codex"):
			doc = json.loads((SOURCE / "session-master-kit" / "templates" / ("hooks.%s.example.json" % name)).read_text(encoding="utf-8"))
			found = []

			def walk(node):
				if isinstance(node, dict):
					if "matcher" in node:
						found.append(node["matcher"])
					for value in node.values():
						walk(value)
				elif isinstance(node, list):
					for value in node:
						walk(value)
			walk(doc)
			for tool in ("run_shell_command",) + (("shell_command",) if name == "codex" else ()):	# Codex tests the whole name
				self.assertTrue(any(re.search(m, tool) for m in found if m), (name, tool))


class Consent(unittest.TestCase):
	"""An approval question starts a job only when it was approved."""
	def outcome(self, ref, answer, approval=True):
		values = {"Q1": {"turn": "master", "last": 1}, "Q1/1": {"turn": "answer", "text": answer}}
		facts = types.SimpleNamespace(state={"jobs": []}, values=lambda: values, threads=lambda: {
			1: {"approval": {"x": 1} if approval else None, "messages": [{"side": "author", "text": answer}]}})
		return starts._question(ref, {"start": {"passed": {}}}, facts)[0]

	def test_bare_wait(self):
		self.assertEqual(self.outcome("Q1", "no, leave it"), "never")
		self.assertEqual(self.outcome("Q1", "Approved A (run it)"), "ok")
		self.assertEqual(self.outcome("Q1", "no, leave it", approval=False), "ok")

	def test_choice(self):
		self.assertEqual(self.outcome("Q1=a", "Approved A (run it)"), "ok")
		self.assertNotEqual(self.outcome("Q1=a", "Approved B (skip it)"), "ok")


class Guard(unittest.TestCase):
	"""Own loops and quoted words pass; foreign writes and unknown paths stay refused."""
	def reason(self, command):
		lock = sys.modules[MASTER.master_blocks.__module__]
		with mock.patch.object(lock, "master_blocks", return_value="lead"):
			return MASTER._hook_builtin_reason({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(HOME),
			                                    "agent_id": "a1"})

	def test_own_folder_passes(self):
		job = ".smk/agents/job"
		for command in ('W=$PWD/%s; for D in "$W/clone" "$W/base"; do cp -cRp sample "$D/"; done' % job,
		                'for D in %s/clone %s/base; do cp -cR sample "$D/"; done' % (job, job),
		                "cat > %s/x.sh <<'E'\nD=$(cd \"$(dirname \"$0\")\" && pwd); for f in a b; do cp -c \"$f\" \"$D/$f\"; done\nE" % job,
		                'for f in %s/*; do grep -nE "\\bfoo\\b|^#.*x" "$f"; done' % job):
			self.assertFalse(self.reason(command), command)

	def test_quoted_patterns(self):
		self.assertFalse(self.reason("grep -rn 'x.*' session-master-kit --include=*.py | head"))
		self.assertTrue(self.reason("grep -c 'x.*' a; cp a session-master-kit/session-master-config.json"))

	def test_foreign_writes_stay_refused(self):
		for command in ('W=$PWD/outside; for D in "$W/a"; do cp -cR sample "$D/"; done',
		                'for D in .smk/agents/job/clone outside; do cp -cR sample "$D/"; done',
		                'for f in clone/*; do cp -cR "$f" outside/; done',
		                'W=/x/foreign; cp -cR sample "$W/"'):
			self.assertTrue(self.reason(command), command)


class End(unittest.TestCase):
	"""What `agent-done` asks of a finished job."""
	BRIEF = "Status file: first line `Hard rules read: docs/hard-rules.md`. Put your report in report.md with JUDGEMENT CALLS\n"

	def missing(self, status, report, brief=None):
		work = HOME / "end" / str(self.id()).rsplit(".", 1)[-1]
		work.mkdir(parents=True, exist_ok=True)
		(work / "brief.md").write_text(brief or self.BRIEF, encoding="utf-8")
		(work / "status.md").write_text(status, encoding="utf-8")
		if report is None:
			(work / "report.md").unlink(missing_ok=True)
		else:
			(work / "report.md").write_text(report, encoding="utf-8")
		entry = {"status": str(work / "status.md"), "work_dir": str(work), "agent": "end-%s" % work.name}
		a = types.SimpleNamespace(reg=[entry], handoff=False, force=False, result=None, name="end")
		try:
			results._done_evidence(a)
		except KitError as ex:
			return str(ex)
		return ""

	GOOD = "Hard rules read: docs/hard-rules.md\nSTATUS: DONE\n"

	def test_complete_passes(self):
		self.assertEqual(self.missing(self.GOOD, "JUDGEMENT CALLS: none\nSTATUS: DONE\n"), "")

	def test_reading_line_first(self):
		self.assertIn("first line", self.missing("work\n" + self.GOOD, "JUDGEMENT CALLS: none\n"))
		self.assertIn("first line", self.missing("Hard rules read: other.md\nSTATUS: DONE\n", "JUDGEMENT CALLS: none\n"))

	def test_heading_needs_text(self):
		self.assertIn("no text below JUDGEMENT CALLS", self.missing(self.GOOD, "JUDGEMENT CALLS:\n\n"))

	def test_named_report(self):
		self.assertIn("report-x.md", self.missing(self.GOOD, "JUDGEMENT CALLS: none\n", self.BRIEF + "Write the report in report-x.md\n"))
		self.assertIn("no report file report.md", self.missing(self.GOOD, None, "Write report.md with your results.\n"))


if __name__ == "__main__":
	unittest.main(verbosity=1)
