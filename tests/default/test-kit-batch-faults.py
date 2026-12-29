#!/usr/bin/env python3
"""`master.py batch`: no change is lost, exchanged or installed unchecked: fault numbers are given once, a change that needs the one taken
out goes out with it, edits of a file that goes are kept, a dependent change keeps its files through split and rejoin, the install puts in
the bytes that passed, and commands keep their arguments. Temp folders only. Usage: python3 -I test-kit-batch-faults.py [KIT_ROOT]"""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, ENV, PROJ, STATE, T, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
os.environ.update(ENV)
tkit.load("master", folder=os.path.join(PROJ, "session-master-kit"))
from smk.base.errors import KitError  # noqa: E402
from smk.upkeep import batch, batch_check, batch_run  # noqa: E402


class Flow(BatchCase):
	"""Whole commands in a temporary project."""

	def on_top(self, job, first, old, new):
		"""Add a change of calc.py that is made on top of the patch of the job FIRST."""
		with batch_run.sparse(PROJ, ["calc.py"]) as tmp:
			self.assertEqual(batch_run.apply(tmp, {"patch": os.path.join(T, first + ".patch")}), [])
			before = tkit.read(os.path.join(tmp, "calc.py"))
		original = self.text("calc.py")
		tkit.write(os.path.join(PROJ, "calc.py"), before)
		try:
			self.change(job, "calc.py", old, new)
		finally:
			tkit.write(os.path.join(PROJ, "calc.py"), original)

	def third_failure(self, job, place, between=lambda: None):
		"""Let JOB fail until it is taken out; BETWEEN runs after the second repair. Return the output of the last repair."""
		for turn in range(3):
			self.ok("batch", "fault", "1", job, place, "bad %d" % turn)
			out = self.ok("batch", "repair", "1")
			if turn == 1:
				between()
			if turn < 2:
				self.ok("batch", "fixed", "1", *[str(f["id"]) for f in self.open_faults()])
		return out

	def test_a_change_that_needs_the_one_taken_out(self):
		"""It goes out too, as an open fault that says so; its text does not disappear behind an `applied`."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.on_top("b", "a", "return 'y'", "return 'y' + 'b'")
		self.joined()
		self.assertIn("'y' + 'b'", tkit.read(os.path.join(self.joint(), "calc.py")))
		out = self.third_failure("a", "calc.py")
		self.assertIn("does not fit without a: b", out)
		self.assertEqual([(c["job"], c["applied"]) for c in self.batches()["1"]["changes"]], [("b", False)])
		self.assertEqual([(f["job"], f["source"]) for f in self.open_faults()], [("b", "merge")])
		self.assertIn("return 'x'", tkit.read(os.path.join(self.joint(), "calc.py")))
		self.assertIn("in repair", self.fail_with("batch", "passed", "1"))

	def test_the_edits_of_a_file_that_goes_out(self):
		"""A new file that was edited in the joint copy is kept beside the batch when its change is taken out."""
		self.two()
		self.joined()
		out = self.third_failure("b", "other.py", lambda: self.edit("other.py", "B = 1", "B = 2"))
		self.assertFalse(os.path.exists(os.path.join(self.joint(), "other.py")))
		self.assertEqual(tkit.read(os.path.join(STATE, "batch-1", "taken-out", "b", "other.py")), "B = 2\n")
		self.assertIn("is kept", out)

	def test_fault_numbers_are_given_once(self):
		"""After a change went out with its fault, the next fault has a new number, and an old record with one number twice is put right."""
		self.two()
		self.joined()
		self.ok("batch", "fault", "1", "b", "other.py", "first")
		self.ok("batch", "fault", "1", "a", "calc.py", "second")

		def edit(fn):
			path = os.path.join(STATE, "batches.json")
			data = json.loads(tkit.read(path))
			fn(data["batches"]["1"])
			tkit.write(path, json.dumps(data))
		edit(lambda r: [c.update(repairs=2) for c in r["changes"] if c["job"] == "b"])
		self.ok("batch", "repair", "1")
		self.ok("batch", "fault", "1", "a", "calc.py", "third")
		self.assertEqual([f["id"] for f in self.batches()["1"]["faults"]], [2, 3])
		edit(lambda r: r["faults"][1].update(id=2))
		self.ok("batch", "fixed", "1", "2")
		self.assertEqual([f["text"] for f in self.open_faults()], ["third"])

	def test_a_dependent_change_keeps_its_files(self):
		"""A change that fits only after another one stays with it at the size limit."""
		self.config(max_lines=2)
		self.change("b", "other.py", None, "B = 1\n")
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.on_top("c", "a", "return 'y'", "return 'z'")
		self.assertIn("size limit: a, c go into batch 2", self.joined())
		self.assertEqual([c["job"] for c in self.batches()["2"]["changes"]], ["a", "c"])

	def test_the_files_of_a_change_set_aside_go(self):
		"""The rejoin after a failed test starts from every file of the change that is out."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.on_top("c", "a", "return a + b\n\n\ndef name():\n\treturn 'y'", "return a - b\n\n\ndef name():\n\treturn 'z'")
		path = os.path.join(T, "c.patch")
		tkit.write(path, tkit.read(path) + "--- /dev/null\n+++ b/other.py\n@@ -0,0 +1 @@\n+C = 1\n")
		self.ok("batch", "add", "c", "--patch", path, "--test", self.test)
		self.assertIn("set aside: c", self.joined())
		self.assertFalse(os.path.exists(os.path.join(self.joint(), "other.py")))

	def test_install_puts_in_the_bytes_that_passed(self):
		"""A file of the joint copy that changes after the check of the install stops it before the first write."""
		self.two()
		self.joined()
		self.ok("batch", "passed", "1")
		before = self.text("calc.py")
		C = batch_run._copies()
		path, scan, plan = self.joint(), C.scan_changes, C.plan_merge

		def late(*args, **kw):
			"""Another process writes between the check and the plan."""
			self.edit("calc.py", "'y'", "'unchecked'")
			return plan(*args, **kw)
		info = {"path": path, "base": "b", "source": PROJ, "manifest": json.loads(tkit.read(self.manifest()))}
		record = {"project": "home", "state": "passed", "passed_sha": "b:" + C.changes_sha(scan(info)), "changes": []}
		with patch.object(batch_run, "_batch", return_value=record), patch.object(batch_run, "source_of", return_value=PROJ), \
		     patch.object(C, "copy_info", return_value=info), patch.object(C, "plan_merge", late), patch.object(batch_run, "_change") as saved, \
		     patch.object(C, "target_lock", lambda target: batch_run.contextlib.nullcontext()):
			with self.assertRaises(KitError) as stop:
				batch_run.install("1")
			self.assertIn("calc.py", str(stop.exception))
			self.assertFalse(saved.called)
			self.assertEqual(self.text("calc.py"), before)
			self.assertFalse(os.path.exists(os.path.join(PROJ, "other.py")))
			self.edit("calc.py", "'unchecked'", "'y'")
			with patch.object(C, "plan_merge", return_value=([{"path": "calc.py", "conflicts": 1}], "conflict", {})), \
			     patch.object(C, "apply_actions") as written, self.assertRaises(KitError):
				batch_run.install("1")
			self.assertFalse(written.called)

	def manifest(self):
		"""The manifest file of the joint copy."""
		return next(os.path.join(top, name) for top, _dirs, names in os.walk(T) for name in names
		            if name == "batch-1.json" and "copies" in top)


class Parts(unittest.TestCase):
	"""Single functions."""

	def test_a_copy_that_cannot_be_made_leaves_nothing(self):
		"""The temporary folder goes when filling it fails."""
		made = tkit.temp_dir("kit-batch-")
		with patch.object(batch_run.folders, "temp_folder", return_value=made), patch.object(batch_run, "_put", side_effect=OSError("full")):
			with self.assertRaises(OSError), batch_run.sparse(PROJ, []):
				pass
		self.assertFalse(os.path.exists(made))

	def test_changed_lines_that_look_like_headers(self):
		"""Lines beginning with -- and ++ count on both sides of the size where the way of comparing changes."""
		for filler in (10, 30000):
			rest = b"same\n" * filler
			self.assertEqual(batch_run.changed_lines({"f": (rest + b"-- old\n", rest + b"++ new\n")}), 2, filler)

	def test_a_list_command_keeps_its_arguments(self):
		"""copies.test as a list: spaces, quotes and empty arguments arrive as they are."""
		argv = [sys.executable, "-c", "print('a b')", "", "x\"y"]
		C = SimpleNamespace(_cfg=lambda source: {"test": argv}, test_argv=batch_run._copies().test_argv)
		ran = []
		C.run_tests = lambda folder, argv, job: ran.append(argv) or (True, "log", [])
		with patch.object(batch_run, "_copies", return_value=C), \
		     patch.object(batch_run, "throwaway", lambda *a: batch_run.contextlib.nullcontext("copy")):
			for command in batch_run._commands({"changes": [{"applied": True}]}, "source").values():
				batch_run._test("source", "folder", command, "job")
		self.assertEqual(ran, [argv])

	def test_equal_lines_are_told_apart(self):
		"""The same break at two places has two ids, also with another number of such places; a single one keeps its id."""
		def ids(after):
			return [m[0] for m in batch_check.mutants("a.js", "", after) if m[4] == ""]
		one, two, three = ids("x()\n"), ids("x()\ny()\nx()\n"), ids("x()\nx()\nx()\n")
		self.assertEqual(len(set(two)), 3)
		self.assertEqual(len(set(three)), 3)
		self.assertFalse(set(two[::2]) & set(three))
		self.assertEqual(one, ids("x()\ny()\n")[:1])

	def check(self, spec, tests, **data):
		"""Run the check with stand-ins -> (test commands, saved data)."""
		ran, folder = [], tkit.temp_dir("kit-batch-")
		C = SimpleNamespace(test_argv=batch_run._copies().test_argv, run_tests=lambda folder, argv, job: ran.append(argv) or (True, "", []))
		run = SimpleNamespace(source_of=lambda key: folder, measure=lambda *a: ({"calc.js": (b"", b"x()\n")}, []), apply=lambda *a: [],
		                      _copies=lambda: C, throwaway=lambda *a: batch_run.contextlib.nullcontext(folder))
		with patch.object(batch_check, "batch_run", run), patch.object(batch_check, "covering", return_value=tests), \
		     patch.object(batch_check, "_find", return_value=("home", {"job": "a", "test": None})), \
		     patch.object(batch, "setting", lambda name, key: spec if name == "check_test" else 1), patch.object(batch, "read", return_value=data), \
		     patch.object(batch, "_update", lambda fn: fn(data)):
			batch_check.check("a", out=lambda line: None)
		return ran, data

	def test_a_test_file_with_a_space(self):
		"""The name of a test file is one argument, with a template as text or list and without one."""
		for spec in ("run -x {test}", ["run", "-x", "{test}"]):
			self.assertEqual(self.check(spec, ["test a.py"])[0], [["run", "-x", "test a.py"]])
		self.assertEqual(self.check(None, ["test a.py"])[0], [[sys.executable, "-I", "test a.py"]])

	def test_a_check_without_tests_is_recorded(self):
		"""An earlier count does not stay when no test belongs to the change any more."""
		self.assertNotEqual(self.check(None, [], checks={"a": 7})[1]["checks"]["a"], 7)


if __name__ == "__main__":
	unittest.main()
