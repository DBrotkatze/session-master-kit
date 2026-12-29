"""The tests that GitHub runs (the smoke pack) wait for no fixed time, take no fixed port and stay below two seconds."""
import ast
import glob
import json
import os
import re
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

MAX_SLEEP, MAX_SECONDS = 0.5, 2.0


def fixed(node):
	"""The number that the expression NODE is, else None."""
	return node.value if isinstance(node, ast.Constant) and type(node.value) in (int, float) else None


def is_port(node):
	return 1024 <= (fixed(node) or 0) <= 65535


def problems(text):
	"""(line, what) for every own sleep of MAX_SLEEP and more and every fixed port of the test source TEXT."""
	found = []
	for node in ast.walk(ast.parse(text)):
		if isinstance(node, ast.Call):
			name = getattr(node.func, "attr", getattr(node.func, "id", ""))
			if name == "sleep" and node.args and (fixed(node.args[0]) or 0) >= MAX_SLEEP:
				found.append((node.lineno, "sleeps %s s" % fixed(node.args[0])))
			if any(k.arg == "port" and is_port(k.value) for k in node.keywords):
				found.append((node.lineno, "fixed port"))
		elif isinstance(node, ast.Tuple) and len(node.elts) == 2:
			host = node.elts[0].value if isinstance(node.elts[0], ast.Constant) else None
			if host in ("", "127.0.0.1", "localhost", "0.0.0.0") and is_port(node.elts[1]):
				found.append((node.lineno, "fixed port"))
		if isinstance(node, (ast.List, ast.Tuple)):
			for option, value in zip(node.elts, node.elts[1:]):
				if isinstance(option, ast.Constant) and option.value == "--port" and str(getattr(value, "value", "0")) not in ("0", ""):
					found.append((node.lineno, "fixed port"))
		elif isinstance(node, ast.Constant) and isinstance(node.value, str):
			waits = [float(n) for n in re.findall(r"(?:^|[;&|]\s*|\btime\.)sleep[ (](\d+(?:\.\d+)?)", node.value)]
			if waits and max(waits) >= MAX_SLEEP:
				found.append((node.lineno, "sleeps %s s in a command" % max(waits)))
	return sorted(set(found))


def slow(names, timings):
	"""The files of NAMES that TIMINGS records above MAX_SECONDS."""
	return sorted("%s %s s" % (name, seconds) for pack in timings.values() for name, seconds in pack.items()
	              if name in names and seconds > MAX_SECONDS)


def smoke_files(root):
	"""The files that `run-packs.py --smoke` discovers."""
	return sorted(glob.glob(os.path.join(root, "tests", "smoke", "test*.py")))


class CiList(unittest.TestCase):
	def test_no_own_sleep_and_no_fixed_port(self):
		files = smoke_files(tkit.ROOT)
		self.assertTrue(files)
		found = []
		for path in files:
			with open(path, encoding="utf-8") as stream:
				found += ["%s:%d %s" % (os.path.basename(path), line, what) for line, what in problems(stream.read())]
		self.assertEqual(found, [], "move the check to tests/integration/ or wait for the event")

	def test_no_file_is_recorded_above_two_seconds(self):
		with open(os.path.join(tkit.TESTS, "timings.json"), encoding="utf-8") as stream:
			timings = json.load(stream)
		names = {os.path.basename(p) for p in smoke_files(tkit.ROOT)}
		self.assertEqual(slow(names, timings), [], "move the check to tests/integration/")

	# breach: 10d
	def test_a_planted_sleep_port_and_slow_file_are_found(self):
		text = ("import time, socket, subprocess\ntime.sleep(1)\nsocket.socket().bind(('127.0.0.1', 8765))\n"
		        "subprocess.run(['x', '--port', '8765'])\nsubprocess.run('sleep 3', shell=True)\nServer(port=9000)\n")
		self.assertEqual([line for line, _ in problems(text)], [2, 3, 4, 5, 6])
		self.assertEqual([len(problems(one)) for one in ("x = ('--port', '8765')", "x = ['--port', '8765']", "x = ('--port', '0')")], [1, 1, 0])
		self.assertEqual(slow({"test_a.py"}, {"smoke": {"test_a.py": 2.5, "other.py": 9}}), ["test_a.py 2.5 s"])

	def test_a_short_wait_and_a_free_port_pass(self):
		text = ("import time, socket\ntime.sleep(0.05)\ntime.sleep(delay)\nsocket.socket().bind(('127.0.0.1', 0))\n"
		        "run(['x', '--port', '0'])\n'sleep 0.1'\n'it sleeps 3 hours'\n")
		self.assertEqual(problems(text), [])
		self.assertEqual(slow({"test_a.py"}, {"default": {"test_a.py": 2.0}}), [])


if __name__ == "__main__":
	unittest.main()
