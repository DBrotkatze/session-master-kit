"""Providers, usage and readers: quota rows and probes, session statistics, snapshots, saved settings, transcripts, reader text."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)
sys.path.pop(0)

sys.dont_write_bytecode = True
_HOME = tempfile.TemporaryDirectory(prefix="smk review home ")
os.environ.update(HOME=_HOME.name, USERPROFILE=_HOME.name, SESSION_MASTER_DIR=os.path.join(_HOME.name, "state"),
                  SESSION_MASTER_PROJECT_DIR=_HOME.name)
os.environ.pop("SMK_QUOTA_CACHE_ONLY", None)
sys.path.insert(0, tkit.KIT)
import kit_loader  # noqa: E402
sys.modules["smk_kit_loader"] = kit_loader
kit_loader.CACHE_WRITES = False
P = kit_loader.providers()
from smk.base import platform_compat as PC
from smk.usage import provider_quota as Q, session_stats as S, context_tuning as CT
from smk.providers import discovery, models, files
from smk import readers

STAMP = "2026-08-15T10:00"
NOW = 1786788600
PRICES = {"claude-opus-4-6": [10, 0, 0, 0], "claude-haiku-4-5": [1, 0, 0, 0]}


def put(path, rows):
	path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def request(mid, model, tokens, content=""):
	return dict(type="assistant", timestamp=STAMP + ":00Z",
	            message=dict(id=mid, model=model, usage=dict(input_tokens=tokens), content=[dict(type="text", text=content)]))


class Review(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory(prefix="smk review ")
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)
		for target in (patch.object(S, "STATE", tmp.name), patch.object(S, "LEDGER", str(self.dir / "session-stats.jsonl")),
		               patch.object(S, "CWD", tmp.name), patch.object(S, "PROJECTS", True)):
			target.start()
			self.addCleanup(target.stop)

	def sample(self, rows):
		path = self.dir / "mix.jsonl"
		put(path, rows)
		return S.collect_sessions([dict(sid="mix", provider="claude", files=[(str(path), "session")])], False)

	def test_quota_counts_every_project(self):
		S.upsert([dict(file="session.jsonl", provider="aider", kind="session", project_id=p, fresh=60, start=STAMP)
		          for p in ("home", "other")])
		self.assertEqual(Q._collect_local_stats_usage(str(self.dir), {}, NOW)["aider"]["tokens_24h"], 120)

	def test_login_block_survives_a_damaged_statistics_row(self):
		(self.dir / "provider-login-errors.json").write_text(json.dumps({"gpt": "probe-cmd"}))
		put(self.dir / "session-stats.jsonl", [dict(file="a", provider="gpt", kind="session", input=1, model="gpt-6",
		                                            price_extra={"gpt-6": [1]})])
		config = {"pricing": {"gpt-6": [1, 1, 1, 1]}}
		self.assertEqual(P.estimate_usd(dict(model="gpt-6", price_extra={"gpt-6": [1]}), config), 0.0)
		with patch.object(Q.P, "detect_provider_available", return_value=True), \
		     patch.object(Q, "probe_provider_quota", side_effect=IndexError):
			usable, reason = Q.provider_usable("gpt", str(self.dir), config, {}, "gpt")
		self.assertFalse(usable, reason)

	def test_a_slow_collector_keeps_the_newer_sample(self):
		slow = self.sample([request("a", "claude-opus-4-6", 1000)])
		fast = self.sample([request("a", "claude-opus-4-6", 1000), request("b", "claude-haiku-4-5", 1000)])
		S.upsert(fast)
		S.upsert(slow)
		self.assertEqual([r["fresh"] for r in S._read_rows()], [2000])

	def test_every_model_is_priced_at_its_own_rate(self):
		rows = self.sample([request("a", "claude-opus-4-6", 1000), request("b", "claude-haiku-4-5", 1000)])
		self.assertAlmostEqual(P.estimate_usd(rows[0], PRICES), 0.011)
		self.assertNotIn("price_other", self.sample([request("a", "claude-opus-4-6", 1000)])[0])

	def test_probe_without_a_finite_number(self):
		for text in ('{"remaining_pct":"NaN"}', '{"remaining_pct":"inf"}'):
			with patch.object(PC, "run_shell_capture", return_value=SimpleNamespace(stdout=text, stderr="", returncode=0)):
				self.assertIsNone(Q._run_probe_command("dummy"))

	def test_slow_usage_call_is_still_read(self):
		reply = json.dumps({"result": "Current week (all models): 82% used · resets Dec 28 at 2am (Europe/London)"})
		def capture(argv, timeout=5, cwd=None):
			if timeout < 45:	# a loaded machine: the CLI alone takes about 10 s of processor time
				raise TimeoutError
			return SimpleNamespace(stdout=reply, stderr="", returncode=0)
		(self.dir / "claude-statusline.json").write_text(json.dumps({"fetched_at": 1.0, "windows": []}))
		with patch.object(Q.PC, "run_shell_capture", capture), patch("shutil.which", return_value="claude"), \
		     patch.object(Q, "cache_only", return_value=False):
			P.provider("claude")._refresh_claude_usage(Q, str(self.dir), {}, NOW)
		self.assertEqual(json.loads((self.dir / "claude-statusline.json").read_text())["fetched_at"], NOW)

	def test_acknowledging_an_old_snapshot_keeps_the_new_one_pending(self):
		def write(path, text):
			Path(path).write_text(text)
		CT.write_snapshot(str(self.dir), dict(session_id="first"), write)
		old = CT.read_snapshot(str(self.dir))
		CT.write_snapshot(str(self.dir), dict(session_id="second"), write)
		CT.mark_reinjected(str(self.dir), write, snapshot=old)
		new = CT.read_snapshot(str(self.dir))
		self.assertTrue(new["pending"])
		CT.mark_reinjected(str(self.dir), write, snapshot=new)
		self.assertFalse(CT.read_snapshot(str(self.dir))["pending"])

	def test_damaged_settings_stay_until_replaced(self):
		doc = self.dir / "general-settings.json"
		doc.write_text("{")
		with patch.object(models, "write_atomic", side_effect=OSError("full")), self.assertRaises(OSError):
			models.read_or_keep(str(doc))
		self.assertFalse(models.self_compaction_on(models.saved_settings(str(self.dir), {}, path=str(doc))))
		saved, aside = models.read_or_keep(str(doc))
		self.assertEqual(Path(aside).read_text(), "{")
		self.assertEqual(saved, {"self_compaction": False})

	def test_two_damaged_copies_in_one_second(self):
		doc = self.dir / "document"
		with patch.object(files.time, "strftime", return_value="same-second"):
			doc.write_text("one")
			one = files.keep_damaged(str(doc))
			doc.write_text("two")
			two = files.keep_damaged(str(doc))
		self.assertEqual((Path(one).read_text(), Path(two).read_text()), ("one", "two"))

	def test_line_separator_inside_a_record(self):
		path = self.dir / "mix.jsonl"
		put(path, [request("a", "claude-opus-4-6", 1), request("b", "claude-haiku-4-5", 1, "line\u2028break")])
		self.assertEqual(P.last_model(str(path)), "claude-haiku-4-5")

	def test_replaced_transcript(self):
		path, other = self.dir / "transcript", self.dir / "replacement"
		put(path, [{"cwd": str(self.dir / "first")}])
		self.assertEqual(discovery.transcript_cwd(str(path)), str(self.dir / "first"))
		self.assertTrue(discovery._file_mentions_project(str(path), str(self.dir / "first")))
		put(other, [{"cwd": str(self.dir / "second")}])
		other.replace(path)
		self.assertEqual(discovery.transcript_cwd(str(path)), str(self.dir / "second"))
		self.assertFalse(discovery._file_mentions_project(str(path), str(self.dir / "first")))

	def test_surrogates_in_reader_text(self):
		for name, text in (("a.properties", r"face=\uD83D\uDE00 \uD800"), ("a.json", r'{"face":"\ud83d\ude00 \ud800"}')):
			row = readers.reader_for(name).parse(readers.Source(name, text)).data[0]
			(row.signature + row.text).encode("utf-8")
			self.assertIn("\U0001F600", row.signature)


if __name__ == "__main__":
	unittest.main()
