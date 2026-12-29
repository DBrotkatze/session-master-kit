"""The Apply button of the lines of the page that tell the user to run a kit command. Only the commands of the fixed table COMMANDS are run; the
page sends a name of it and the token of the preview. A run goes on in the background and the preview reports it."""
import hashlib
import json
import os
import sys
import threading

from smk.dashboard import actions_core, shared, tool_notice


def _copies_not_written():
	"""True while the Ledger panel says that the project copies are not written."""
	return any(line.endswith("-> master.py ledger-copies") for line in shared.ledger.copies_lines())


def _pause_file_unreadable():
	"""True while the pause file of the task loop is damaged, so that `start` repairs it and overrules no stop: what is neither a stop
	nor a session pause of the loop."""
	try:
		with open(os.path.join(shared.M.STATE, "plugins", "task_progress", "task-loop-pause.json"), encoding="utf-8") as f:
			saved = json.load(f)
		return not (isinstance(saved, dict) and (saved.get("stopped") is True or set(saved) == {"pid", "lstart", "fence_token"}))
	except FileNotFoundError:
		return False
	except (OSError, ValueError):
		return True


# name -> arguments of master.py, what Apply does, whether the page shows the line that asks for it
COMMANDS = {
	"ledger-copies": (("ledger-copies",), "Writes the copies and lists of the ledger into the projects.", _copies_not_written),
	"perf": (("perf",), "Prints the speed measurements. No file changes.", lambda: True),
	"task-loop-start": (("task-loop", "start"), "Replaces the damaged pause file and starts the task loop.", _pause_file_unreadable),
}

_locks = {name: threading.Lock() for name in COMMANDS}	# one run of a command at a time
_jobs = {}	# name -> the last run: running, exit_code, output


def _asked(name):
	if not COMMANDS[name][2]():
		raise tool_notice.Refused("The panel no longer asks for this command. Refresh the panel.")


def _plan(name):
	"""(command text, argv, description) of NAME."""
	if name not in COMMANDS:
		raise tool_notice.Refused("This command is not in the list.")
	args, text, _ = COMMANDS[name]
	command = " ".join(("python3 -I %s/master.py" % shared.M.KIT_REL,) + args)
	return command, [sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py"), *args], text


def _token(argv):
	return hashlib.sha256("\0".join(argv).encode()).hexdigest()


def preview(name):
	"""What Apply would run, the token that Apply wants back and the last run."""
	command, argv, text = _plan(name)
	last = _jobs.get(name)
	if not last:
		_asked(name)
	return dict(tool=name, command=command, text=text, token=_token(argv), last=dict(last) if last else None)


def _run(name, argv, env):
	done = dict(running=False, exit_code=None, output="")
	try:
		code, output = tool_notice._run(argv, env.get("PATH", os.defpath), env=env, cwd=shared.M.PROJECT)
		done.update(exit_code=code, output=output)
	finally:
		_jobs[name] = done
		_locks[name].release()


def apply(name, token):
	"""Start the command that the preview with TOKEN showed."""
	command, argv, _ = _plan(name)
	if _token(argv) != token:
		raise tool_notice.Refused("The command changed since the preview: preview again.")
	if not _locks[name].acquire(blocking=False):
		raise tool_notice.Refused("This command is already running.")
	previous = _jobs.get(name)
	try:
		_asked(name)
		env = actions_core._master_env()[0]
		_jobs[name] = dict(running=True, exit_code=None, output="")
		threading.Thread(target=_run, args=(name, argv, env), daemon=True).start()
	except BaseException:
		if previous is None:
			_jobs.pop(name, None)
		else:
			_jobs[name] = previous
		_locks[name].release()
		raise
	return dict(message="Started: %s" % command)
