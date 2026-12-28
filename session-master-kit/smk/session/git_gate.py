"""One-use exceptions to the home Git policy, serialized with master changes."""
import os
import re
import time
from contextlib import contextmanager

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import settings
from smk.session import home, locking, master_lock, processes


def enabled():
	"""Home is opt-in, even when other folders have a Git policy."""
	guard = home.CONFIG.get("git_guard")
	settings.checked("git", home.CONFIG.get("git"))	# names a wrong value
	return guard is True or guard in ("read-only", "deny") or home.CONFIG.get("git") in ("read-only", "deny", "commit")


ONLY_COMMAND = 'with "git": "commit" the master commits and pushes only with master.py git-commit'
PLAIN = "a permit is for a plain commit (-m, -F, -a, -q, paths behind --) or a plain push (-q, -u, a remote's name, one branch or tag)"
_REF = r"[\w][\w./-]*"
_PUSHED = re.compile("%s(?::%s)?" % (_REF, _REF))


def why_not(args):
	"""Why no permit covers the call `git ARGS` (its words from `commit` or `push` on), None when one can. Only what adds a commit or sends one
	branch or tag forward counts: nothing that forces, deletes, rewrites, skips a hook or names a repository by its address."""
	if home.CONFIG.get("git") == "commit":
		return ONLY_COMMAND
	rest = list(args[1:])
	return None if (_plain_commit if args[0] == "commit" else _plain_push)(rest) else PLAIN


def _plain_commit(rest):
	"""True when the words REST behind `git commit` only give the message, stage changed files (-a) or name paths."""
	while rest:
		word = rest.pop(0)
		if word == "--":
			return True
		valued = re.fullmatch(r"-[aq]*[mF](.*)", word, re.S)
		if word in ("--message", "--file") or valued and not valued[1]:
			if not rest:
				return False
			rest.pop(0)
		elif not (valued or word.startswith(("--message=", "--file=")) or word in ("--all", "--quiet") or re.fullmatch(r"-[aq]+", word)) and word.startswith("-"):
			return False
	return True


def _plain_push(rest):
	"""True when the words REST behind `git push` name at most a remote and one branch or tag."""
	names = [w for w in rest if w not in ("-q", "--quiet", "-u", "--set-upstream")]
	return not names or len(names) < 3 and bool(re.fullmatch(r"\w[\w.-]*", names[0])) and all(map(_PUSHED.fullmatch, names[1:]))


AGENT_ENV = ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID")	# set in the processes of a started agent


@contextmanager
def master_only(what="The Git gate", session_id=None):
	"""Hold the claim lock while checking identity and changing the permit; WHAT names the caller in a refusal."""
	if any(os.environ.get(k) for k in AGENT_ENV):
		raise KitError(what + " is master-only.")
	me = processes.session_pid()
	os.makedirs(os.path.dirname(master_lock.GUARD), exist_ok=True)
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		lock = master_lock.read_lock() or {}
		if (not me or not lock.get("name") or processes.owner_state(lock) != "alive"
		    or master_lock.owner_mismatch(lock, me, session_id)):
			raise KitError(what + " requires a live master claim by this session.")
		yield {key: lock.get(key) for key in ("pid", "lstart", "fence_token")}


def _log(event, permit, **details):
	"""Record gate transitions without copying Git arguments or messages."""
	row = dict(permit, event=event, time=int(time.time()), **details)
	PC.state_files().append_jsonl(os.path.join(home.STATE, "git-gate.jsonl"), [row], fsync=True)


def open_gate(scope, minutes):
	"""Replace any outstanding permit with one for the current master claim."""
	if not enabled():
		raise KitError('Enable "git_guard": true in the home project configuration first.')
	if home.CONFIG.get("git") == "commit":
		raise KitError("No permit: %s." % ONLY_COMMAND)
	with master_only() as owner:
		permit = dict(owner=owner, scope=scope, expires=int(time.time()) + 60 * minutes)
		path = os.path.join(home.STATE, "git-gate.json")
		locking.write_json(path, permit)
		try:
			_log("open", permit)
		except OSError:
			locking._unlink_retry(path)
			raise


def consume(args, session_id):
	"""Remove the permit that covers the call `git ARGS` before allowing the hook, including under concurrent calls."""
	command = args[0]
	if why_not(args):
		return False
	path = os.path.join(home.STATE, "git-gate.json")
	if not os.path.isfile(path):
		return False
	with master_only(session_id=session_id) as owner:
		permit = locking.read_json(path, {})
		if not isinstance(permit, dict) or permit.get("owner") != owner:
			return False
		expires = permit.get("expires")
		if type(expires) is not int or expires <= time.time():
			locking._unlink_retry(path)
			_log("expired", permit)
			return False
		if permit.get("scope") not in (command, "both"):
			return False
		if not locking._unlink_retry(path):
			return False
		_log("used", permit, command=command)
		return True
