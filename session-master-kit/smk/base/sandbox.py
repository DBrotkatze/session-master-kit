"""The guard of the kit's own tests: while the mark KIT_TEST_SANDBOX is set (tests/kit.py sets it, started programs inherit it), no code of
the process changes a database or state file of the kit outside the box of the test (the folders the mark names), or opens a database there
in any mode. A link is judged by what it leads to. Without the mark nothing is watched.

Python reports every file it opens, renames or removes to an audit hook, so one function covers the kit, the tests and `shutil`."""
import _thread
import os
import re
import sys

MARK = "KIT_TEST_SANDBOX"  # the box: the folders of the test run, separated like PATH
LIVE = "KIT_TEST_LIVE"  # state folders of the machine, noted before a test sets its own
_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_NAMED = re.compile(r"(?i)\.sqlite(?:$|[-.])")
_PATHS = {"os.remove": 1, "os.rmdir": 1, "os.rename": 2, "os.truncate": 1, "os.link": 2, "shutil.rmtree": 1, "shutil.move": 2}
_busy = set()  # the threads which are in a check: their own file calls are not checked again, those of other threads are


class SandboxError(RuntimeError):
	"""No OSError: code that passes over a file it cannot write must not pass over this."""


def _real(path, follow=True):
	"""The place PATH leads to. FOLLOW False: a link at the end stays itself, as for a call which removes or replaces the name."""
	path = os.fsdecode(path)
	folder, name = os.path.split(path)
	if follow or name in ("", ".", ".."):
		return os.path.normcase(os.path.realpath(path))
	return os.path.normcase(os.path.join(os.path.realpath(folder or "."), name))


def _folders(name):
	return [_real(x) for x in os.environ.get(name, "").split(os.pathsep) if x]


def _in(path, folder):
	return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def refused(path, follow=True, database=False):
	"""PATH lies outside the box and is a database or state file of the kit or a folder which holds such; DATABASE: PATH is opened as one."""
	path = _real(path, follow)
	if any(_in(path, box) for box in _folders(MARK)):
		return False
	return (database or ".smk" in path.split(os.sep) or bool(_NAMED.search(os.path.basename(path))) or os.path.isdir(os.path.join(path, ".smk"))
	        or any(_in(path, live) or _in(live, path) for live in _folders(LIVE)))


def _database(name):
	"""The file which sqlite3 opens for NAME, None for a database in memory."""
	path = os.fsdecode(name)
	if path.startswith("file:"):
		from urllib.parse import unquote, urlsplit
		address = urlsplit(path)
		if "mode=memory" in address.query:
			return None
		path = unquote(address.path)
		if os.name == "nt" and re.match(r"/[A-Za-z]:", path):
			path = path[1:]
	return None if path in ("", ":memory:") else path


def _targets(event, args):
	"""(path, follow) for every path which EVENT is about to change or to open as a database."""
	if event == "open":
		path, mode, flags = args
		if isinstance(path, (str, bytes)) and (flags or 0) & _WRITES:
			return [(path, True)]
	elif event == "sqlite3.connect":
		path = _database(args[0])
		return [] if path is None else [(path, True)]
	elif event == "os.truncate" or event in _PATHS and not any(isinstance(x, int) and x != -1 for x in args[_PATHS[event]:]):
		# (with the number of an open folder it is a name below that folder, which was tested itself)
		paths = [x for x in args[:_PATHS[event]] if not isinstance(x, int)]
		if event in ("os.truncate", "os.link"):
			return [(x, True) for x in paths]
		if event == "shutil.move":	# into a folder, also through a link to one
			return [(x, n == 1 and os.path.isdir(x)) for n, x in enumerate(paths)]
		return [(x, False) for x in paths]
	return []


def _watch(event, args):
	if event != "open" and event != "sqlite3.connect" and event not in _PATHS or not os.environ.get(MARK):
		return
	thread = _thread.get_ident()
	if thread in _busy:
		return
	_busy.add(thread)
	try:
		database = event == "sqlite3.connect"
		wrong = next((path for path, follow in _targets(event, args) if refused(path, follow, database)), None)
	finally:
		_busy.discard(thread)
	if wrong is not None:
		text = "TEST SANDBOX: %s of %s refused: a kit database or state file outside the temporary folder of the test" % (event, os.fsdecode(wrong))
		sys.stderr.write(text + "\n")
		raise SandboxError(text)


def guard():
	"""Watch this process from now on, once."""
	if os.environ.get(MARK) and not getattr(sys, "kit_test_sandbox", False):
		sys.kit_test_sandbox = True
		sys.addaudithook(_watch)
