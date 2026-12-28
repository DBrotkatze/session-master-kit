"""The offline quota signal of Claude Code: a long-running reader does not look through all transcripts at every call."""
import os
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, tkit.KIT)
import provider_quota as Q  # noqa: E402
from smk.base import reuse  # noqa: E402


class OfflineQuotaKept(unittest.TestCase):
	"""Two asks of a reader that keeps values, and two of a caller that decides about a start."""

	def setUp(self):
		"""No answer of another test."""
		kept = patch.dict(reuse._KEPT, clear=True)
		kept.start()
		self.addCleanup(kept.stop)

	def looks(self, block):
		"""How often two asks look at the transcripts within BLOCK."""
		claude = Q.P.get_provider("claude")
		with patch.object(claude, "_probe_claude_native", return_value=None) as look, block:
			claude.quota_offline(Q, 1.0)
			claude.quota_offline(Q, 2.0)
		return look.call_count

	def test_the_quota_answer_takes_the_kept_look(self):
		"""The probe without a forced refresh does not read the transcripts again within reuse.on."""
		claude = Q.P.get_provider("claude")
		with patch.object(claude, "_refresh_claude_usage", return_value=None), patch.object(claude, "_probe_claude_usage", return_value=None), \
		     patch.object(claude, "_probe_claude_native", return_value=None) as look, reuse.on():
			for now in (1.0, 2.0):
				claude.quota_native(Q, "unused", {}, now)
		self.assertEqual(look.call_count, 1)

	def test_long_running_reader_looks_once(self):
		"""Within reuse.on the second ask takes the kept answer."""
		self.assertEqual(self.looks(reuse.on()), 1)

	def test_a_kept_answer_ends_after_30_seconds(self):
		"""A reset or a new limit shows after at most 30 seconds."""
		claude, clock = Q.P.get_provider("claude"), [1000.0]
		with patch.object(claude, "_probe_claude_native", side_effect=["first", "second"]), \
		     patch.object(reuse.time, "monotonic", lambda: clock[0]), reuse.on():
			answers = []
			for clock[0] in (1000.0, 1029.0, 1030.0):
				answers.append(claude.quota_offline(Q, 1.0))
		self.assertEqual(answers, ["first", "first", "second"])

	def test_each_account_has_its_own_answer(self):
		"""Another CLAUDE_CONFIG_DIR is another account."""
		claude = Q.P.get_provider("claude")
		with patch.object(claude, "_probe_claude_native", side_effect=["first", "second"]), reuse.on():
			answers = []
			for home in ("one", "two", "one"):
				with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": home}):
					answers.append(claude.quota_offline(Q, 1.0))
		self.assertEqual(answers, ["first", "second", "first"])

	def test_others_look_every_time(self):
		"""Outside it every ask reads."""
		import contextlib
		self.assertEqual(self.looks(contextlib.nullcontext()), 2)


if __name__ == "__main__":
	unittest.main()
