"""The code of the kit as one package. Layers: base < readers; imports point down (tests/default/test-kit-imports.py)."""
import os

if os.environ.get("KIT_TEST_SANDBOX"):	# a test runs, and this process may not have called the loader: smk/base/sandbox.py
	# run by its path: the package itself imports no layer
	_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "base", "sandbox.py")
	with open(_file, encoding="utf-8") as _f:
		_space = {"__name__": "kit_test_sandbox"}
		exec(compile(_f.read(), _file, "exec"), _space)
	_space["guard"]()
