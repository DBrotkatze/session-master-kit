"""q-write, q-add, q-reply, q-action: the message never becomes a script argument or a picture list."""
import os
from pathlib import Path
import sys
import unittest
for _name in [k for k in os.environ if k.startswith(("SMK_AGENT", "SESSION_MASTER_", "CLAUDE_", "MASTER_"))]:
	del os.environ[_name]  # the cases act as a master, also when an agent runs them
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402, F401  (shared test helper)
import dashfix as F  # noqa: E402
from dash_request import Client  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0\0\0\x13\0\0\0\x0b" + b"\x08\x02\0\0\0"


class Arguments(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		F.build()
		os.environ.update(F.ENV)
		cls.ledger = Client(F.KIT).api.D.M._submod("ledger")
		folder = Path(F.PROJ) / "args"
		folder.mkdir(exist_ok=True)
		(folder / "run.sh").write_text("#!/bin/sh\necho hello\n", encoding="utf-8", newline="\n")
		(folder / "run.sh").chmod(0o755)
		cls.script = "args/run.sh"
		cls.pictures = []
		for name in ("a.png", "b.png", "c.png"):
			(folder / name).write_bytes(PNG)
			cls.pictures.append(str(folder / name))

	def ok(self, *args):
		code, out = F.cli(*args)
		self.assertEqual(code, 0, out)
		return out

	def question(self):
		return int(self.ok("q-add", "--title", "Arguments", "Which one?").split("added Q")[1].split(":")[0])

	def asked(self):
		"""A conversation the author started: q-reply answers it."""
		return self.ledger.chat_write("ask", text="Which one?", project="home")

	def events(self):
		return self.ledger.ledger_events(False)

	def stored(self, n):
		return [e for e in self.events() if e.get("kind") == "q" and str(e.get("id")) == str(n)]

	def texts(self, n):
		return [e.get("text") for e in self.stored(n) if e.get("text")]

	def buttons(self, n):
		return [e["actions"] for e in self.stored(n) if e.get("event") == "script"][-1]

	def refused(self, say, *args):
		before = len(self.events())
		code, out = F.cli(*args)
		self.assertNotEqual(code, 0, out)
		self.assertIn(say, out)
		self.assertEqual(len(self.events()), before, out)

	def test_text_after_two_dashes_is_the_text(self):
		n = self.question()
		for command in ("q-write", "q-reply"):
			text = "Text of %s with `--action` in it" % command
			if command == "q-write":
				self.ok(command, n, "--replace", "--action", "Demo", self.script, "one", "--", text)
				self.assertEqual(self.buttons(n)[0]["args"], ["one"])
				self.ok(command, n, "--replace", "--picture", self.pictures[0], "--", text + " again")
			else:
				n = self.asked()
				self.ok(command, n, "--picture", self.pictures[0], "--", text)
			self.assertTrue(any(t.startswith(text) for t in self.texts(n)), self.texts(n))
		out = self.ok("q-add", "--title", "Added", "--action", "Demo", self.script, "--", "Added text?")
		n = int(out.split("added Q")[1].split(":")[0])
		self.assertIn("Added text?", self.texts(n)[0])
		self.assertEqual(self.buttons(n)[0]["args"], [])

	def test_script_arguments_end_at_the_next_option(self):
		n = self.question()
		self.ok("q-write", n, "--replace", "--action", "Demo", self.script, "--quick", "--ask", "--", "Run it?")
		self.assertEqual(self.buttons(n)[0]["args"], ["--quick"])
		self.assertIn("Run it?", self.texts(n)[-1])

	def test_several_pictures_after_one_option(self):
		n = self.question()
		self.ok("q-write", n, "--replace", "--picture", *self.pictures, "--", "Three pictures")
		m = self.asked()
		self.ok("q-reply", m, "--picture", *self.pictures[:2], "Two pictures")
		out = self.ok("q-add", "--title", "Pictures", "--picture", *self.pictures, "--", "Look?")
		added = int(out.split("added Q")[1].split(":")[0])
		for number, text in ((n, "Three pictures"), (m, "Two pictures"), (added, "Look?")):
			self.assertIn(text, self.texts(number), self.texts(number))
		self.assertFalse([t for t in self.texts(n) if ".png " in t])

	def test_refused_and_nothing_stored(self):
		n = self.question()
		path, script = self.pictures[1], self.script
		say = "begins with the path of a file"
		self.refused(say, "q-write", n, "--replace", "--picture", self.pictures[0], "--", path + " and text")
		self.refused(say, "q-reply", n, path + " and text")
		self.refused(say, "q-write", n, "--note", "--", path)
		self.refused(say, "q-add", "--title", "T", path, "text")
		for bad in ("two\nlines", "x" * 301):
			for args in (("q-write", n, "--replace", "text", "--action", "L", script, bad), ("q-action", n, "--action", "L", script, bad),
			             ("q-add", "--title", "T", "text", "--action", "L", script, bad)):
				self.refused("short one-line", *args)
		for command in (("q-write", n, "--replace"), ("q-reply", n), ("q-add", "--title", "T")):
			self.refused("before --", *command, "stray", "--", "text")
		self.refused("does not exist", "q-write", n, "--replace", "--picture", self.pictures[0], "missing.png", "--", "text")


if __name__ == "__main__":
	unittest.main()
