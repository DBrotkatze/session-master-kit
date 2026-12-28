"""q-show reads one question from its own records: the same text as from the whole ledger, and no projection of the whole ledger."""
import contextlib
import io
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import dashfix as F
from dash_request import Client

ROOT = Path(__file__).resolve().parents[2]


class ShowOneQuestion(unittest.TestCase):
	"""A ledger with an open, an answered and a second open question."""

	@classmethod
	def setUpClass(cls):
		"""Load the ledger from a temporary kit copy and add the questions."""
		tkit.copy_kit(F.KIT, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", "plugins"))
		Path(F.ENV["HOME"]).mkdir(exist_ok=True)
		os.environ.update(F.ENV)
		master = Client(F.KIT).api.D.M
		cls.ledger = master._submod("ledger")
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		F.cli("claim", "reader", check=True)
		cls.numbers = [int(re.search(r"added Q(\d+)", F.cli("q-add", "--title", t, "Choose " + t, check=True)[1])[1])
		               for t in ("first", "second", "third")]
		F.cli("q-answer", cls.numbers[1], "Yes", check=True)
		from smk.ledger import history, replay, store
		cls.history, cls.replay, cls.store = history, replay, store

	def show(self, n):
		"""(printed text, conversations projected by each call of question_threads)."""
		sizes, real = [], self.replay.question_threads

		def counting(events):
			found = real(events)
			sizes.append(len(found))
			return found

		out = io.StringIO()
		with patch.object(self.replay, "question_threads", counting), contextlib.redirect_stdout(out):
			self.history.item_show("q", n)
		return out.getvalue(), sizes

	def test_only_the_shown_question_is_projected(self):
		"""Open and answered questions print their own text; every projection holds that one conversation, twice in all."""
		for n, title in zip(self.numbers, ("first", "second", "third")):
			text, sizes = self.show(n)
			self.assertIn("Choose " + title, text)
			self.assertEqual(sizes, [1, 1])

	def test_same_block_and_events_as_the_whole_ledger(self):
		"""The printed question block and its last events equal those of a read of the whole ledger."""
		opened, answered = self.replay.ledger_replay("q", self.store.ledger_events())
		for block in list(opened) + list(answered):
			n = self.replay.q_num(block)
			text = self.show(n)[0]
			self.assertIn(self.history._trim_conversation(block, n).rstrip("\n"), text)
			last = [e for e in self.store.ledger_events(False) if e.get("kind") == "q" and str(e.get("id")) == str(n)][-1]
			self.assertIn(str(last.get("event")), text.rstrip().splitlines()[-1])


if __name__ == "__main__":
	unittest.main()
