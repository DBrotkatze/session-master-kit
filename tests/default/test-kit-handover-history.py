#!/usr/bin/env python3
"""Fast handover generation, refusal attribution and test/CI dashboard history checks."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"


load = tkit.load_path


M = load("test_handover_master", Path(tkit.kit_path("master", folder=KIT)))
H = M._submod("handover")
R = M._submod("run_history")


class Handover(unittest.TestCase):
	"""Check live registry and ledger rendering and master ownership."""

	def test_sections(self):
		"""Keep active, waiting and queued records aligned with task and question state."""
		L = M._submod("ledger")
		events = [{"kind": "t", "id": n, "event": "add", "title": f"Task {n}"} for n in range(1, 8)]
		events += [
			{"kind": "q", "id": 9, "event": "add", "title": "Approve output"},
			{"kind": "q", "id": 10, "event": "ask", "title": "Explain result", "text": "How?"},
			{"kind": "q", "id": 11, "event": "add", "title": "Closed question"},
			{"kind": "q", "id": 11, "event": "answer", "text": "Yes"},
			{"kind": "t", "id": 2, "event": "block", "on": ["Q9", "Q11"]},
			{"kind": "t", "id": 3, "event": "pause", "reason": "Deferred"},
			{"kind": "t", "id": 4, "event": "done", "text": "Complete"},
			{"kind": "t", "id": 5, "event": "block", "on": ["Q11"]},
		]
		for event in events:
			event["date"] = "2026-01-01"
		procs = [
			{"kind": "agent", "agent": "worker", "tasks": [1], "owner": "lead", "status": "worker.md", "worker_pid": os.getpid(), "worker_lstart": M.proc_start_time(os.getpid())},
			{"kind": "agent", "agent": "finished", "done": True, "tasks": [5]},
			{"pid": 30, "what": "check", "owner": "lead"},
		]
		with patch.object(L, "ledger_mode", return_value=True), patch.object(L, "ledger_events", return_value=events), \
		     patch.object(L, "progress_states", return_value={6: "review", 7: "in_progress"}), \
		     patch.object(M, "read_procs", return_value=procs), patch.object(M, "proc_alive", return_value=True):
			self.assertEqual(H.sections(), {"Running": ["T1 · worker · lead · worker.md", "PID 30 · lead · check", "T7 Task 7"],
			                                "Waiting": ["Q9 Approve output", "T2 Task 2 (BLOCKED: waits for Q9)",
			                                            "T3 Task 3 (PAUSED: Deferred)", "T6 Task 6 (review)"],
			                                "Next": ["Q10 Explain result (reply)", "T5 Task 5"]})

			from smk.session import services
			with patch.object(services, "status_lines", return_value=["queue running"]):
				live = H.live_rows()
			self.assertEqual(live[3][2], ["queue running"])
			self.assertIn("T1 worker worker.md", live[0][2])
			self.assertEqual(live[1][2], ["Q9 Approve output"])
			self.assertEqual(live[2][2], ["T2 BLOCKED: waits for Q9", "T3 PAUSED: Deferred"])

	def test_block(self):
		"""Opt in once, preserve manual bytes and refuse ambiguous markers."""
		with tempfile.TemporaryDirectory() as tmp:
			path = Path(tmp) / "note"
			before = b"Notes\r\nmanual"
			path.write_bytes(before)
			with patch.multiple(M, REPO=tmp, HANDOVER="note", GUARD=str(Path(tmp) / "guard")), \
			     patch.object(H, "_require_master"), patch.object(H, "live_rows", create=True, return_value=[
			         ("Agents", "procs", ["T1 worker worker.md"]), ("Questions", "q-list", ["Q2 Decide"]),
			         ("Held", "t-list", ["T3 paused"]), ("Services", "services", ["queue alive"])]) as rows:
				H.refresh()
				rows.assert_not_called()
				H.cli(["--add-block"])
				first = path.read_bytes()
				self.assertTrue(first.startswith(before + b"\r\n<!--"))
				self.assertIn(b"Q2 Decide", first)
				self.assertNotIn(b"\n", first.replace(b"\r\n", b""))
				with patch.object(H, "_publish", side_effect=AssertionError("needless write")):
					H.refresh()
				rows.return_value[1][2].append("Q4 Added")
				path.write_bytes(first + b"Tail")
				stamp = path.stat().st_mtime_ns
				H.refresh()
				self.assertEqual(path.stat().st_mtime_ns, stamp)
				self.assertEqual(path.read_bytes(), first.replace(b"Q2 Decide", b"Q2 Decide\r\n- Q4 Added") + b"Tail")
				with patch.object(H, "_require_master", side_effect=PermissionError):
					rows.return_value[1][2].append("Q5 Latest")
					H.auto_refresh()
					self.assertNotIn(b"Q5 Latest", path.read_bytes())
				bad = first + first
				path.write_bytes(bad)
				H.refresh()
				self.assertEqual(path.read_bytes(), bad)

	def test_conflict(self):
		"""An editor save during rendering wins. A failed publication leaves the original."""
		with tempfile.TemporaryDirectory() as tmp:
			path = Path(tmp) / "note"
			note = b"Manual\n<!-- smk:live -->\nold\n<!-- /smk:live -->\n"
			path.write_bytes(note)

			def save():
				path.write_bytes(b"Edit " + note)
				return []

			with patch.multiple(M, REPO=tmp, HANDOVER="note", GUARD=str(Path(tmp) / "guard")), \
			     patch.object(H, "_require_master"), patch.object(H, "live_rows", side_effect=save):
				with self.assertRaises(OSError):
					H.refresh()
				self.assertEqual(path.read_bytes(), b"Edit " + note)
				with patch.object(H, "live_rows", return_value=[]), patch.object(os, "fsync", side_effect=OSError):
					with self.assertRaises(OSError):
						H.refresh()
				self.assertEqual(path.read_bytes(), b"Edit " + note)

	def test_size_hints(self):
		"""A long generated list must never crowd manual paragraphs out of the warning."""
		from smk.session import handover
		note = "Top\n\n<!-- smk:live -->\n" + "Generated" * 100 + "\n<!-- /smk:live -->\n\nEditor note\n  continued\n\nLast"
		with redirect_stdout(io.StringIO()) as out:
			handover.longest_manual(note)
		self.assertNotIn("Generated", out.getvalue())
		self.assertIn("line 7 (23 chars): Editor note", out.getvalue())

	def test_budget(self):
		"""Every category gets space and an exact overflow count."""
		block = H.live_block([(str(i), cmd, ["x" * 500] * 100) for i, cmd in enumerate(("procs", "q-list", "t-list", "services"))], "\r\n")
		self.assertLessEqual(len(block), 1800)
		self.assertEqual(block.count("and 98 more"), 4)
		self.assertIn("more: q-list", block)

	def test_refresh_preserves_manual_text(self):
		"""Only a named live master can write. Preview and repeated refresh are safe."""
		before = (b"# State\r\n\r\n```md\r\n## Running\r\nexample\r\n```\r\n\r\n"
		          b"## Running\r\n\r\nold\r\n\r\n## Notes\r\n\r\nManual note\r\n\r\n"
		          b"## Waiting for the user\r\n\r\nold\r\n\r\n## Next\r\nold\r\n")
		with tempfile.TemporaryDirectory() as tmp:
			path = Path(tmp) / "handover.md"
			path.write_bytes(before)
			with patch.multiple(M, REPO=tmp, HANDOVER="handover.md", GUARD=str(Path(tmp) / "guard")), \
			     patch.object(M, "session_pid", return_value=12), patch.object(M, "owner_state", return_value="alive"), \
			     patch.object(M, "read_lock", return_value={"name": "lead", "pid": 9}) as lock, \
			     patch.object(H, "sections", return_value={"Running": [], "Waiting": ["Q2 Waiting"], "Next": ["T5 Next"]}), \
			     redirect_stdout(io.StringIO()) as out:
				H.cli(["--preview"])
				self.assertIn("Q2 Waiting", out.getvalue())
				self.assertEqual(path.read_bytes(), before)
				with self.assertRaisesRegex(M.KitError, "master-only"):
					H.cli([])
				self.assertEqual(path.read_bytes(), before)
				lock.return_value = None
				with self.assertRaisesRegex(M.KitError, "Claim the master"):
					H.cli([])
				lock.return_value = {"name": "lead", "pid": 12}
				H.cli([])
				after = path.read_bytes()
				self.assertIn(b"```md\r\n## Running\r\nexample\r\n```", after)
				self.assertIn(b"## Notes\r\n\r\nManual note\r\n", after)
				self.assertIn(b"## Waiting\r\n\r\n- Q2 Waiting", after)
				self.assertNotIn(b"\n", after.replace(b"\r\n", b""))
				H.cli([])
				self.assertEqual(path.read_bytes(), after)
				self.assertIn("already current", out.getvalue())


class History(unittest.TestCase):
	"""Check hook events, local pack writes and the records."""

	def setUp(self):
		"""Isolate the state and dashboard objects per test."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.folder = Path(tmp.name)
		self.files = M.PC.state_files()
		state = patch.object(M, "STATE", tmp.name)
		state.start()
		self.addCleanup(state.stop)

	def test_refused_hook_only(self):
		"""Use a provider agent ID and keep command arguments out of the history."""
		(self.folder / "procs.json").write_text(json.dumps([
			{"kind": "agent", "agent_id": "abc", "agent": "worker"}
		]), encoding="utf-8")
		payload = {"tool_name": "Bash", "agent_id": "abc", "session_id": "main",
		           "tool_input": {"command": 'VALUE="private" "/some path/tool.sh" --secret private'}}
		for check, decision in (([], 0), (["check detail"], 2)):
			with patch.object(M, "plugin_hook_checks", return_value=(check, [])), \
			     patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stderr(io.StringIO()):
				self.assertEqual(M.hook(), decision)
		rows = json.loads((self.folder / R.REFUSALS).read_text(encoding="utf-8"))
		self.assertEqual(len(rows), 1)
		self.assertEqual((rows[0]["agent"], rows[0]["tool"], rows[0]["gate"]), ("worker", "tool.sh", "Plugin check"))
		self.assertNotIn("private", (self.folder / R.REFUSALS).read_text(encoding="utf-8"))

	def test_pack_timings_and_projects(self):
		"""Measure one pack per project and store timings and refusals under their project."""
		with patch.dict(os.environ, {"CI": "", "GITHUB_ACTIONS": ""}):
			R.record_pack(M.PC, str(self.folder), "default", "2026-01-01T10:00:00+00:00",
			              0.125, Counter(PASS=2, FAIL=1, SKIP=1))
			R.record_pack(M.PC, str(self.folder), "extra pack", "2026-01-02T10:00:00+00:00",
			              62, Counter(PASS=1), project_id="extra")

		def stored(name):
			return json.loads((self.folder / name).read_text(encoding="utf-8"))

		pack, extra = stored(R.TEST_PACKS)
		self.assertEqual((extra["name"], extra["duration_s"], extra["project_id"]), ("extra pack", 62, "extra"))
		self.assertEqual((pack["source"], pack["result"], pack["duration_s"]), ("local_pack", "failed", 0.125))
		self.assertEqual(pack["counts"], {"pass": 2, "fail": 1, "skip": 1})
		for key in ("home", "extra"):
			R.record_refusal(M.P, M.STATE, {"project_id": key, "agent_id": "abc"}, "Plugin check")
		self.assertEqual(sorted(row["project_id"] for row in stored(R.REFUSALS)), ["extra", "home"])


if __name__ == "__main__":
	unittest.main(verbosity=2)
