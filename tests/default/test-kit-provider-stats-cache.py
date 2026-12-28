"""Provider usage of a short process: same figures as a full read, only appended statistics lines are parsed."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, tkit.KIT)
import provider_quota as Q  # noqa: E402


def line(session, tokens, age=60):
	"""One statistics row of SESSION with TOKENS fresh tokens, AGE seconds old."""
	start = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - age))
	return json.dumps({"provider": "claude", "session": session, "start": start, "fresh": tokens, "est_usd": 0.5, "targets": ["x"]}) + "\n"


class StatsCache(unittest.TestCase):
	"""The statistics file of one state folder."""

	def setUp(self):
		"""A state folder with two sessions."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.state, self.path = folder.name, os.path.join(folder.name, "session-stats.jsonl")
		self.write(line("a", 10) + line("b", 20))

	def write(self, text, mode="w"):
		"""Write TEXT to the statistics file."""
		with open(self.path, mode, encoding="utf-8") as f:
			f.write(text)

	def usage(self):
		"""(claude tokens of 24 h, lines parsed) of one read."""
		parsed, real = [], json.loads

		def counting(text, *args, **kwargs):
			parsed.append(text)
			return real(text, *args, **kwargs)

		with patch.object(Q.json, "loads", counting):
			tokens = Q._collect_local_stats_usage(self.state)["claude"]["tokens_24h"]
		return tokens, len(parsed)

	def test_only_new_lines_are_parsed(self):
		"""A second read parses nothing; an appended row replaces its session's figure and is the one line parsed."""
		self.assertEqual(self.usage(), (30, 2))
		self.assertEqual(self.usage(), (30, 0))
		self.write(line("a", 15, age=0), "a")
		self.assertEqual(self.usage(), (35, 1))

	def test_rewrite_cut_line_and_bad_cache_give_the_full_read(self):
		"""A rewritten file or a damaged cache is read whole; a line without its end counts and is read again."""
		self.usage()
		self.write(line("c", 7))
		self.assertEqual(self.usage(), (7, 1))
		self.write(line("d", 2).rstrip("\n"), "a")
		self.assertEqual(self.usage()[0], 9)
		self.write("\n", "a")
		self.assertEqual(self.usage(), (9, 1))
		with open(os.path.join(self.state, Q.STATS_CACHE), "wb") as f:
			f.write(b"not a cache")
		self.assertEqual(self.usage(), (9, 2))


if __name__ == "__main__":
	unittest.main(failfast=True)
