"""Code of codex-patch-hook.py: the script is a thin entry point that loads this module."""
import contextlib
import importlib.util
import io
import json
import os
import runpy
import sys

from smk.hooks import edit_paths

KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
KIT = KIT_DIR


def main():
	"""Hook entry point: run the master hook and the write gate for every file of the patch on stdin; return the first non-zero exit code (0 = allow)."""
	try:
		raw = json.loads(edit_paths.call_text())
	except Exception:
		return 0	# fail open on an unreadable payload
	if not isinstance(raw, dict):
		return 0
	inp = raw.get("tool_input")
	inp = inp if isinstance(inp, dict) else {}
	try:
		spec = importlib.util.spec_from_file_location("session_master", os.path.join(KIT, "master.py"))
		master = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(master)
		master.attach_facade(master)
		hook = master.pre_tool_hook
	except Exception:
		print("BLOCKED: the safety check 'codex-patch' cannot load. Try again; if it stays, run the installer of the kit again.", file=sys.stderr)
		return 2
	from smk.session import home
	if edit_paths.invalid_text(raw):
		return 2
	paths = list(dict.fromkeys(os.path.normpath(path) for path, _ in edit_paths.targets(raw, home.REPO))) or [""]
	# A successful check must not emit multiple JSON decisions or pre-approve a later file.
	with contextlib.redirect_stdout(io.StringIO()):
		for path in paths:
			event = dict(raw, provider="gpt", tool_input=dict(inp, file_path=path))
			payload = json.dumps(event)
			sys.stdin = io.StringIO(payload)
			rc = hook()
			if rc:
				return rc
			sys.stdin = io.StringIO(payload)
			try:
				runpy.run_path(os.path.join(KIT, "write-gate-hook.py"))
			except SystemExit as ex:
				if ex.code:
					return ex.code
	return 0
