"""Who may call the gate: `person-add`, `person-list`, `person-off` and `gate-log`, for the master only.

The people are in <state>/gate/people.json, the log of the calls in <state>/gate/log.jsonl; both are readable by the user only. A
name is used once: after `person-off` a key line that was left installed can never work again. Nothing here touches ssh: `person-add`
prints the line that the owner of the computer puts into authorized_keys. Standard library only.
"""
import base64
import binascii
import hashlib
import json
import os
import re
import shlex
import sys
import time

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import folders
from smk.session import agent_commands, home, master_lock, processes

NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
ROLES = ("reader",)
_LATER = ("developer", "master", "owner")
_KEY_TYPES = ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
              "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")
LOG_BYTES = 5 * 1000 * 1000	# then the log becomes log.jsonl.1
# refusals which a caller can repeat without end: one row per person, reason and minute; the others are counted
_COUNTED = ("rate", "busy", "no-access", "error")
USAGE = ("usage: master.py person-add NAME --role reader --project KEY[,KEY] --key-file FILE [--since YYYY-MM-DD] | person-list | "
         "person-off NAME | gate-log [--person NAME]")


def folder():
	"""The gate's folder in the state folder, made for the user only."""
	path = os.path.join(home.STATE, "gate")
	os.makedirs(path, mode=0o700, exist_ok=True)
	os.chmod(path, 0o700)
	return path


def read():
	"""{name: record} of the people; KitError when the file is damaged (nobody gets in then)."""
	try:
		with open(os.path.join(home.STATE, "gate", "people.json"), encoding="utf-8") as stream:
			found = json.load(stream)
	except FileNotFoundError:
		return {}
	except (OSError, ValueError) as ex:
		raise KitError("the people file of the gate cannot be read: %s" % ex) from ex
	if not isinstance(found, dict) or not all(isinstance(row, dict) for row in found.values()):
		raise KitError("the people file of the gate is damaged")
	return found


def _save(found):
	"""Replace the people file."""
	path = os.path.join(folder(), "people.json")
	part = "%s.%d.tmp" % (path, os.getpid())
	with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as stream:
		json.dump(found, stream, indent=1, sort_keys=True)
	PC.replace_atomic(part, path)


def is_private(key):
	"""True when the setting `private` of the project KEY says so; a mistyped value keeps the project private."""
	row = home.PROJECTS.rows.get(key) if home.PROJECTS and key != "home" else home.CONFIG
	return row is None or row.get("private") not in (None, False)


def shareable(key):
	"""True for a registered project which is not private."""
	return key in (home.PROJECTS.rows if home.PROJECTS else ("home",)) and not is_private(key)


def _public_key(path):
	"""(key type, base64 text, fingerprint) of the public key file PATH: one line, one key, no options."""
	try:
		with open(path, "rb") as stream:
			text = stream.read(20000).decode("utf-8", "replace")
	except OSError as ex:
		raise KitError("person-add: cannot read the key file: %s" % ex) from ex
	if "PRIVATE KEY" in text:
		raise KitError("person-add: this is a private key; the person sends the public one (.pub) and keeps the other")
	lines = [line for line in text.splitlines() if line.strip()]
	words = lines[0].split() if len(lines) == 1 else []
	if len(words) < 2 or words[0] not in _KEY_TYPES:
		raise KitError("person-add: the key file must hold one public key line (%s) without options" % ", ".join(_KEY_TYPES[:2]))
	try:
		blob = base64.b64decode(words[1], validate=True)
	except (binascii.Error, ValueError):
		blob = b""
	kind = words[0].encode()
	if blob[:4 + len(kind)] != len(kind).to_bytes(4, "big") + kind:
		raise KitError("person-add: the key line is damaged")
	return words[0], words[1], "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def key_line(name, kind, blob):
	"""The line for authorized_keys: the key may start the gate as NAME and nothing else. The key's comment is replaced by NAME."""
	program = os.path.join(home.KIT_DIR, "master.py")
	command = " ".join(shlex.quote(word) for word in (sys.executable, "-I", program, "gate", "--person", name))
	return 'restrict,command="%s" %s %s %s' % (command.replace('"', '\\"'), kind, blob, name)


def _options(args, names):
	"""({option: value}, other words) of ARGS; each option of NAMES takes a value and may be given once."""
	found, rest, words = {}, [], iter(args)
	for word in words:
		if not word.startswith("-"):
			rest.append(word)
		elif word in names and word not in found:
			found[word] = next(words, "")
		else:
			raise KitError(USAGE)
	return found, rest


def add(args):
	"""person-add NAME --role reader --project KEY[,KEY] --key-file FILE [--since DATE]."""
	if PC.is_windows():
		raise KitError("person-add: not built for Windows yet")
	given, rest = _options(args, ("--role", "--project", "--key-file", "--since"))
	if len(rest) != 1 or not all(given.get(o) for o in ("--role", "--project", "--key-file")):
		raise KitError(USAGE)
	name, role, since = rest[0], given["--role"], given.get("--since", "")
	if not NAME.fullmatch(name):
		raise KitError("person-add: a name is a small letter, then small letters, digits, - or _ (32 at most)")
	if role not in ROLES:
		raise KitError("person-add: the role %s is not built yet; only: reader" % role if role in _LATER else "person-add: unknown role")
	projects = list(dict.fromkeys(given["--project"].split(",")))
	known = home.PROJECTS.rows if home.PROJECTS else ("home",)
	for key in projects:
		if not shareable(key):
			raise KitError("person-add: %s is %s" % (key, "private" if key in known else "not a registered project"))
	if "--since" in given:
		try:
			since = time.strftime("%Y-%m-%d", time.strptime(since, "%Y-%m-%d"))
		except ValueError:
			raise KitError("person-add: --since takes a date YYYY-MM-DD") from None
	if os.path.realpath(folders.state_dir(home.PROJECT, home.CONFIG, use_environment=False)) != os.path.realpath(home.STATE):
		raise KitError("person-add: the state folder comes from the environment here, which the gate does not read: set it in the settings (state_dir)")
	kind, blob, print_ = _public_key(given["--key-file"])
	with PC.state_files().locked(os.path.join(folder(), "people"), 10, record=False):
		found = read()
		if name in found:
			raise KitError("person-add: the name %s was used before; choose another" % name)
		if any(row.get("key") == print_ and not row.get("off") for row in found.values()):
			raise KitError("person-add: another person already has this key")
		found[name] = {"role": role, "projects": projects, "since": since, "key": print_, "added": int(time.time()), "off": 0}
		_save(found)
	print("%s added: %s of %s, question texts %s." % (name, role, ", ".join(projects), "from " + since if since else "none"))
	print("Sharing an index is sharing the source of these projects.")
	print("The key is NOT installed. The owner of this computer adds the line below to authorized_keys in the .ssh folder of the account\n"
	      "that runs the kit (remote login by ssh must be on). `master.py person-off %s` ends the access; then remove the line.\n" % name)
	print(key_line(name, kind, blob))


def listing():
	"""person-list."""
	found = read()
	for name, row in sorted(found.items()):
		shared = [key if shareable(key) else key + " (not shared now)" for key in row.get("projects", ())]
		print("%s | %s | %s | questions %s | key %s | %s" % (name, row.get("role"), ",".join(shared), row.get("since") or "none",
		      row.get("key"), "off" if row.get("off") else "active"))
	if not found:
		print("nobody: the gate is closed")


def off(args):
	"""person-off NAME: the next call of the person is refused, with the key still installed or not."""
	if len(args) != 1:
		raise KitError(USAGE)
	with PC.state_files().locked(os.path.join(folder(), "people"), 10, record=False):
		found = read()
		if args[0] not in found:
			raise KitError("person-off: nobody of that name")
		found[args[0]]["off"] = found[args[0]].get("off") or int(time.time())
		_save(found)
	print("%s is off. Remove the line ending in \"%s\" from authorized_keys." % (args[0], args[0]))


def _counts():
	"""{"person reason": [minute, refused calls of that minute without a row]}."""
	try:
		with open(os.path.join(home.STATE, "gate", "refused.json"), encoding="utf-8") as stream:
			found = json.load(stream)
		return {key: [str(minute), int(more)] for key, (minute, more) in found.items()}
	except (OSError, ValueError, TypeError, AttributeError):
		return {}


def log(row):
	"""Add one call to the log. A counted refusal gets one row per person, reason and minute; the next such row says how many more
	there were (`more`, `since`)."""
	path = os.path.join(folder(), "log.jsonl")
	with PC.state_files().locked(os.path.join(folder(), "log"), 10, record=False):	# one writer: a full file is moved once
		if row["refused"] in _COUNTED:
			counts, key, minute = _counts(), "%s %s" % (row["person"], row["refused"]), row["time"][:16]
			seen = counts.get(key)
			repeated = bool(seen) and seen[0] == minute
			if repeated:
				seen[1] += 1
			else:
				if seen and seen[1]:
					row = dict(row, more=seen[1], since=seen[0])
				counts[key] = [minute, 0]
			with os.fdopen(os.open(os.path.join(folder(), "refused.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w",
			               encoding="utf-8") as stream:
				json.dump(counts, stream)
			if repeated:
				return
		try:
			if os.path.getsize(path) > LOG_BYTES:
				PC.replace_atomic(path, path + ".1")
		except OSError:
			pass
		handle = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
		try:
			os.write(handle, (json.dumps(row) + "\n").encode())
		finally:
			os.close(handle)


def show_log(args):
	"""gate-log [--person NAME]."""
	given, rest = _options(args, ("--person",))
	if rest:
		raise KitError(USAGE)
	path = os.path.join(home.STATE, "gate", "log.jsonl")
	for part in (path + ".1", path):
		if not os.path.isfile(part):
			continue
		with open(part, encoding="utf-8", errors="replace") as stream:
			for line in stream:
				try:
					row = json.loads(line)
				except ValueError:
					continue
				if "--person" not in given or row.get("person") == given["--person"]:
					# ascii(): no terminal control of a caller reaches the screen
					more = " | +%d more refused in %s" % (row["more"], ascii(str(row.get("since")))[1:-1]) if isinstance(row.get("more"), int) else ""
					print(" | ".join(ascii(str(row.get(f, "")))[1:-1] for f in ("time", "person", "command", "project", "rows", "bytes", "ms", "refused")) + more)
	for key, (minute, more) in sorted(_counts().items()):	# counted, not yet in a row
		who, _, reason = key.rpartition(" ")
		if more and ("--person" not in given or who == given["--person"]):
			print(ascii("%s | %s | %s | +%d more refused" % (minute, who, reason, more))[1:-1])


def cli(name, args):
	"""The four commands of the master."""
	if any(os.environ.get(k) for k in agent_commands.MARKS) and not agent_commands.is_the_master():
		raise KitError("%s: for the master only" % name)
	owner = master_lock.master_blocks(processes.session_pid())
	if owner:
		raise KitError("%s: for the master only, master is %s" % (name, owner))
	if name == "person-add":
		add(args)
	elif name == "person-off":
		off(args)
	elif name == "gate-log":
		show_log(args)
	elif args:
		raise KitError(USAGE)
	else:
		listing()
