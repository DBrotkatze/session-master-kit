#!/usr/bin/env python3
"""`agent-done` closes a job with `STATUS: DONE` only with what its brief asks for: the line `Hard rules read:` at the top of the status
file and, where the final report was kept, its JUDGEMENT CALLS and QUESTIONS fields. A continuation brief names the job's fault list."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

BRIEF = ("0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file.\n"
         "7. REPORT: lines headed DONE, JUDGEMENT CALLS and QUESTIONS; with no question write exactly `QUESTIONS: none`.\n")
READ = "Hard rules read: docs/hard-rules.md\n"
REPORT = "DONE: x\nJUDGEMENT CALLS: none\nQUESTIONS: none\n"


class Evidence(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.project = tkit.temp_project()
		cls.root = Path(cls.project.proj).resolve()
		tkit.copy_kit(str(cls.root / "session-master-kit"))
		(cls.root / "docs" / "agent-status").mkdir(parents=True, exist_ok=True)
		(cls.root / "session-master-kit" / "briefs").mkdir(parents=True, exist_ok=True)
		cls.env = dict(cls.project.env, MASTER_NO_STATS="1", MASTER_NO_BUILD_CHECK="1", MASTER_NO_SELF_TEST="1")

	def run_master(self, *args):
		return tkit.run_script(str(self.root / "session-master-kit" / "master.py"), *args, env=self.env, cwd=str(self.root))

	def job(self, name, status, brief=BRIEF, report=None):
		"""Register the job NAME with the status text STATUS (None: no file), the brief and the kept final report."""
		work = self.root.parent / ("work-" + name)
		work.mkdir(exist_ok=True)
		if brief is not None:
			(self.root / "session-master-kit" / "briefs" / (name + ".md")).write_text(brief, encoding="utf-8")
		rc, out, err = self.run_master("agent-add", "--from", "m", name, "work", "--status", "docs/agent-status/%s.md" % name,
		                               "--work-dir", str(work))
		self.assertEqual(rc, 0, out + err)
		if status is not None:
			(self.root / "docs" / "agent-status" / (name + ".md")).write_text(status, encoding="utf-8")
		if report is not None:
			(work / "report.md").write_text(report, encoding="utf-8")
		return work

	def done(self, name, *more):
		rc, out, err = self.run_master("agent-done", name, *more)
		return rc, out + err

	def test_breaches(self):
		cases = (("bare", "STATUS: DONE\n", None, "Hard rules read"),
		         ("nofile", None, REPORT, "status file"),
		         ("late", "a\nb\nc\nd\ne\nf\ng\n" + READ + "STATUS: DONE\n", None, "Hard rules read"),
		         ("dotted", READ.replace("docs/", ".docs/") + "STATUS: DONE\n", None, "Hard rules read"),
		         ("headings", READ + "STATUS: DONE\n", "JUDGEMENT CALLS:\nCHECKS: one\nQUESTIONS: none\n", "no text below JUDGEMENT CALLS"),
		         ("cost", READ + "STATUS: DONE\n", "JUDGEMENT CALLS: none\nQUESTIONS:\nCOST: 30\n", "no text below QUESTIONS"),
		         ("empty", READ + "STATUS: DONE\n", "", "JUDGEMENT CALLS"),
		         ("quoted", "the line Hard rules read: is missing\nSTATUS: DONE\n", None, "Hard rules read"),
		         ("nojudge", READ + "STATUS: DONE\n", "DONE: x\nQUESTIONS: none\n", "JUDGEMENT CALLS"),
		         ("noquest", READ + "STATUS: DONE\n", "DONE: x\nJUDGEMENT CALLS: none\n", "QUESTIONS"))
		for name, status, report, word in cases:
			with self.subTest(name):
				self.job(name, status, report=report)
				rc, out = self.done(name, "--tokens", "5")
				self.assertNotEqual(rc, 0, out)
				self.assertIn(word, out)
				self.assertNotIn("marked done", out)

	def test_allowed(self):
		cases = (("top", READ + "STATUS: DONE\n", BRIEF, REPORT, ()),
		         ("marked", "- **Hard rules read:** docs/hard-rules.md\nSTATUS: DONE\n", BRIEF, None, ()),
		         ("titled", "# Job\n\n- **Hard rules read:** docs/hard-rules.md\nSTATUS: DONE\n", BRIEF, None, ()),
		         ("prose", READ + "STATUS: DONE\n", BRIEF, "JUDGEMENT CALLS:\nRULES of the project allow it\nQUESTIONS: none\n", ()),
		         ("infile", READ + REPORT + "STATUS: DONE\n", BRIEF, "short\n", ()),
		         ("failed", "STATUS: FAILED no disk\n", BRIEF, None, ()),
		         ("nobrief", "STATUS: DONE\n", None, None, ()),
		         ("noask", "STATUS: DONE\n", "Do the thing.\n", "ok\n", ()),
		         ("bad", None, BRIEF, REPORT, ("--result", "bad")),
		         ("unfinished", None, BRIEF, None, ()),
		         ("forced", "STATUS: DONE\n", BRIEF, None, ("--force",)))
		for name, status, brief, report, more in cases:
			with self.subTest(name):
				self.job(name, status, brief, report)
				rc, out = self.done(name, *more)
				self.assertEqual(rc, 0, out)
				self.assertIn("marked done", out)

	def test_continuation_names_the_fault_list(self):
		work = self.job("cont", READ + "STATUS: HANDOFF\n")
		(work / "faults.md").write_text("a.py:1 wrong\n", encoding="utf-8")
		rc, out, err = self.run_master("brief", "cont", "--continue")
		self.assertEqual(rc, 0, out + err)
		text = "".join(p.read_text(encoding="utf-8") for p in (self.root / "session-master-kit" / "briefs").glob("cont-continue*.md"))
		self.assertIn("faults.md", text)


if __name__ == "__main__":
	unittest.main()
