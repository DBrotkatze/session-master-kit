"""Read by every plain Python child of a test, through the PYTHONPATH which tests/kit.py sets: the guard of the tests
(smk/base/sandbox.py) stands before the first line of the child. Python with -I, -E or -S does not read this file."""
import os
import sys


def _guard():
	if not os.environ.get("KIT_TEST_SANDBOX") or getattr(sys, "kit_test_sandbox", False):
		return
	root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
	path = os.path.join(root, "session-master-kit", "smk", "base", "sandbox.py")
	if os.path.isfile(path):
		with open(path, encoding="utf-8") as f:
			space = {"__name__": "kit_test_sandbox"}
			exec(compile(f.read(), path, "exec"), space)
		space["guard"]()


def _hidden():
	"""Run the sitecustomize of the installation, which this file hides."""
	here = os.path.dirname(os.path.abspath(__file__))
	this = sys.modules.pop(__name__)
	sys.path[:] = [p for p in sys.path if os.path.abspath(p) != here]
	try:
		import sitecustomize  # noqa: F401
	except ModuleNotFoundError as e:
		if e.name != "sitecustomize":
			raise
	finally:
		sys.modules[__name__] = this


_guard()
_hidden()
