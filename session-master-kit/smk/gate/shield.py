"""What `master.py gate` does before the rest of the kit loads: drop the environment of the caller and keep every output of the kit
away from the other person. Only serve.py writes to them, through `out` and `err`. Standard library only."""
import io
import os
import sys

# variables that move the project, the state or an index, or that mark a session or agent
_DROPPED = ("SESSION_MASTER", "MASTER_", "CODE_SEARCH", "DOC_SEARCH", "SMK_", "CLAUDE", "CODEX", "GEMINI", "COPILOT", "OPENCODE", "AGY_")
NO_SERVICE = "refused: the kit cannot serve this call"

out = err = None	# file descriptors of the caller


def raise_shield(loader):
	"""Clean the environment, keep the caller's two outputs and point the process's own at nothing."""
	global out, err
	for name in [n for n in os.environ if n.upper().startswith(_DROPPED)]:
		del os.environ[name]
	os.environ["SESSION_MASTER_SERVER"] = "off"
	os.environ["SMK_SEARCH_NO_METRICS"] = "1"
	loader.CACHE_WRITES = False
	out, err = os.dup(1), os.dup(2)
	null = os.open(os.devnull, os.O_WRONLY)
	os.dup2(null, 1)
	os.dup2(null, 2)
	sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
	sys.excepthook = lambda *_: write(err, NO_SERVICE + "\n")


def write(stream, data):
	"""Write all of DATA (text or bytes) to the descriptor STREAM; a caller who went away is no error."""
	view = memoryview(data.encode("utf-8", "replace") if isinstance(data, str) else data)
	try:
		while view:
			view = view[os.write(stream, view):]
	except OSError:
		pass
