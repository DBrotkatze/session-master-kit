"""The rule "agents read the docs first" (setting `docs_first`): a sub-agent's change of a code file is refused until its session has
searched with doc-search.py or code-search.py, or opened a file of docs/. Called by smk/hooks/before_tool.py after every other check, so a
refused call counts for nothing.

A lookup counts for the project it was made for: `--project KEY` of a search, else the job's or the folder's project; the project of the
document that was read; `--project all` for every one. What frees an agent: a search or a read of docs/ in a shell command (noted here when the call passes), or a Read / Grep of docs/ found in
the agent's own transcript (looked up only when it would be refused). One empty file per agent in <state folder>/docs-first keeps the
answer, so it survives a compaction and a resumed session. A call is refused only after a file proved that this note can be saved; no link
is followed when writing. A search counts once it has completed (a row of the tools in
sqlite-metrics.jsonl since the call, not one of another agent job), whatever it finds; whether it was about the change stays a matter of judgement. The caller lets the call go on
when this check raises (INSTRUCTIONS.md "When a safety check cannot run")."""
import hashlib
import json
import os
import re
import shlex

from smk.base import platform_compat as PC
from smk.base import search_ops
from smk.project import folders
from smk.session import agent_commands, home, shell_commands, write_places

CODE_FILE = re.compile(r"(?:\.(?:java|kt|scala|sbt|py|pyw|sh|bash|zsh|command|js|mjs|cjs|ts|jsx|tsx|vue|svelte|html?|css|scss|xml|properties|sql"
                       r"|c|h|cc|cpp|hpp|cs|go|rs|rb|php|pl|ps1|bat|cmd|swift|gd|lua|dart|gradle)|(?:^|/)(?:Makefile|Dockerfile))$", re.I)
SEARCH_TOOLS = ("doc-search.py", "code-search.py")
QUERIES = {*search_ops.CODE, *search_ops.DOCS}	# not `index` and not help
READERS = {"cat", "head", "tail", "sed", "awk", "nl", "less", "more", "bat", "grep", "egrep", "fgrep", "rg"}
FOLDER = "docs-first"	# in the state folder
PENDING = ".asked"	# behind a note: a search was started; its time
ROUNDING = 0.02	# seconds the clock of a file time may be ahead of the saved end of a search
DISORDER = 60	# seconds a row may stand behind the rows of later searches: longer than a search waits for the file
METRICS = "sqlite-metrics.jsonl"	# in the state folder: one row for every query that the search tools ran
# Which words of a reading command are files. PATTERNS take a pattern or script as their first operand; FLAGS are their options without a
# value; VALUES the options that take the next word. Every other short option of a pattern program leaves the files unknown.
PATTERNS = {"grep", "egrep", "fgrep", "rg", "sed", "awk"}
FLAGS = {"grep": "rRinlLHhovwxcsEFPqIaGz", "egrep": "rRinlLHhovwxcsqIaz", "fgrep": "rRinlLHhovwxcsqIaz", "rg": "inlLHhovwxcsFPqaSuNI",
         "sed": "nErsuz", "awk": ""}
VALUES = {"grep": "ABCmef", "egrep": "ABCmef", "fgrep": "ABCmef", "rg": "ABCmef", "sed": "ef", "awk": "Fvf", "head": "nc", "tail": "nc",
          "nl": "bdfhilnsvw", "less": "pPbhjkoOtTxyz", "more": "pn", "bat": "lHrm"}


def refusal(P, data, edit_paths, cwd, scratch, indexes):
	"""Why the rule refuses the tool call DATA, else None. EDIT_PATHS: the files of an edit call; CWD: where a shell command starts;
	SCRATCH(path): True for a file in the agent's own work folder; INDEXES: smk.search.paths.indexes,
	given by the caller (the search layer is above this one). A call that passes and searches or reads docs is noted."""
	if not home.CONFIG.get("docs_first"):
		return None
	tool = data.get("tool_name")
	if tool not in ("Bash", "Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"):
		return None
	transcript = str(data.get("transcript_path") or "")
	native = P.hook_agent_id(data) or P.transcript_agent_id(transcript) or data.get("agent_id") or data.get("agentId") or ""
	if not native and not agent_commands.started_agent():
		return None	# the master and other plain sessions
	who = "%s#%s" % (data.get("session_id") or data.get("conversationId") or os.environ.get("SMK_AGENT_JOB") or "", native)
	marker = os.path.join(home.STATE, FOLDER, hashlib.sha1(who.encode("utf-8", "replace")).hexdigest()[:24])
	if os.path.exists(marker):	# looked up in every project
		return None
	commands, paths = [], edit_paths
	if tool == "Bash":
		command = str((data.get("tool_input") or {}).get("command", "")).replace("\0", "")
		commands = shell_commands.read(command, cwd, os.environ)
		paths = [shell_commands.plain(w.path) for w in write_places.shell_writes(commands)]
	if os.path.lexists(marker + PENDING) and _completed(marker, "all"):
		_mark(marker)
		return None
	code = [p for p in paths if p and _is_project_code(p) and not _in_work(p) and not scratch(p)]
	missing = []	# (project, its note, one of its files) of the changed code without a look-up
	for path in code:
		key = _project(path)
		note = "%s-%s" % (marker, key)
		if os.path.lexists(note) and not os.path.exists(note) or os.path.lexists(marker):
			raise OSError("the record is a link without a target")	# the check cannot run
		if not os.path.exists(note) and key not in [m[0] for m in missing]:
			missing.append((key, note, path))
	if not missing:
		if not code:
			for command in commands:
				searched, read_keys = _looked_up(command, cwd)
				for key in read_keys:
					_mark("%s-%s" % (marker, key))
				for key in searched:	# it counts once the search has completed
					_pend(marker, key)
		return None
	read = _read_before(P, transcript, native)
	for key, note, path in missing:
		if key in read or _completed(marker, key):
			_mark(note)
			continue
		probe = "%s.%d" % (note, os.getpid())
		_create(probe)	# raises when a search could not free the agent: the check does not run
		os.remove(probe)
		return _message(_search_dir(path), indexes, key)
	return None


def _note(marker, key):
	"""The record of the project KEY ("all": every one) beside MARKER."""
	return marker if key == "all" else "%s-%s" % (marker, key)


def _pend(marker, key):
	"""Note that a search for KEY ("all": every project) was started now: the time of a file. An earlier one that has completed is kept as
	the answer first, so that a later one which fails does not take it away."""
	note = _note(marker, key)
	if os.path.exists(note):
		return
	path = note + PENDING
	if os.path.lexists(path) and _completed(marker, key):
		_mark(note)
		return
	try:
		if not os.path.lexists(path):
			_create(path)
		elif not os.path.islink(path):
			os.utime(path)
	except OSError:
		pass


def _completed(marker, key):
	"""True when a search noted as started for KEY ("all": every project) has completed since: the search tools record each query
	that ran, with its end and the agent job that ran it, in sqlite-metrics.jsonl of the state folder. Parallel searches can save their
	rows in another order than they ended. Native children share a job label, so a completed row can be used only once."""
	job = (os.environ.get("SMK_AGENT_JOB") or "")[:120] or None	# same field as the search tools
	try:
		since = os.stat(_note(marker, key) + PENDING).st_mtime - ROUNDING
		with open(os.path.join(home.STATE, METRICS), encoding="utf-8", errors="replace") as stream:
			lines = stream.readlines()
	except OSError:
		return False
	seen = {}
	for line in reversed(lines):
		try:
			row = json.loads(line)
			if row["ts"] < since - DISORDER:
				return False
			if row["ts"] >= since and row.get("agent") == job and row["ok"] is True and row["op"] in QUERIES and row["tool"] + ".py" in SEARCH_TOOLS \
			   and (key == "all" or row.get("project_id", "home") == key):
				# Identical rows can occur in the same millisecond. Claim each occurrence atomically, even across hook processes.
				seen[line] = seen.get(line, 0) + 1
				receipt = hashlib.sha1(line.encode("utf-8")).hexdigest()
				try:
					_create(os.path.join(home.STATE, FOLDER, "used-%s-%d" % (receipt, seen[line])))
				except FileExistsError:
					continue
				return True
		except (ValueError, KeyError, TypeError):
			continue
	return False


def _project(path):
	"""Key of the project that holds PATH; "home" without one. A working copy belongs to the project of its source."""
	projects = home.PROJECTS
	return (projects and (projects.on_disk(path) or projects.owner(path))) or "home"


def _message(folder, indexes, key):
	"""The refusal: every command complete, the index runs first while the project KEY of the search has no index."""
	current = home.PROJECTS.current() if home.PROJECTS else "home"
	option = "" if key == current else " --project " + shlex.quote(key)
	tool = lambda name: "python3 -I %s%s" % (shlex.quote("%s/%s" % (folder, name)), option)
	first = "" if _indexed(indexes, key) else "first `%s index` and `%s index` (no index yet), then " % tuple(map(tool, SEARCH_TOOLS))
	return ('BLOCKED (agent): rule "agents read the docs of their area before they change code": run %s`%s q "question"` or '
	        '`%s q "words"`, then repeat this call.' % (first, tool(SEARCH_TOOLS[0]), tool(SEARCH_TOOLS[1])))


def _indexed(indexes, key):
	"""True when both search indexes of the project KEY exist."""
	projects = home.PROJECTS
	rag = projects.index(key) if projects and key != projects.current() else projects.rag if projects else folders.index_folder(home.REPO, home.STATE)
	config = projects.search_config(key) if projects else home.CONFIG
	return all(os.path.isfile(p) for p in indexes(home.REPO, config, rag, projects, key).values())


def _in_work(path):
	"""True for a file below the work folder that the agent's start names (SMK_AGENT_WORK)."""
	work = os.environ.get("SMK_AGENT_WORK")
	return bool(work) and PC.path_key(os.path.realpath(path)).startswith(PC.path_key(os.path.realpath(work)).rstrip("/") + "/")


def _mark(marker):
	"""Note that this agent has looked up; a note that cannot be written is left out."""
	try:
		_create(marker)
	except OSError:
		pass


def _create(path):
	"""Make the new empty file PATH. A linked folder or an existing entry, also a link, raises: nothing is written through a link."""
	folder = os.path.dirname(path)
	os.makedirs(folder, exist_ok=True)
	if os.path.islink(folder):
		raise OSError("the record folder is a link")
	os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))


def _root(path):
	"""The folder of the project (the home without one) that holds PATH, else None."""
	key = home.PROJECTS.on_disk(path) if home.PROJECTS else None
	root = os.path.realpath(home.PROJECTS.rows[key]["folder"] if key else home.REPO)
	return root if PC.path_key(os.path.realpath(path)).startswith(PC.path_key(root).rstrip("/") + "/") else None


def _parts(path, root):
	"""The names of PATH below ROOT."""
	return PC.posix_path(os.path.relpath(os.path.realpath(path), root)).split("/")


def _is_project_code(path):
	"""True for a code file, outside docs/, the brief folder and .smk/, of a project that has a docs/ folder."""
	root = _root(path) if CODE_FILE.search(PC.posix_path(path)) else None
	if not root or not os.path.isdir(os.path.join(root, "docs")):
		return False
	parts = _parts(path, root)
	return parts[0] not in ("docs", ".smk") and parts[:3] != ["tools", "agents", "briefs"]


def _is_document(path):
	"""True for an existing file or folder of a project's docs/ that is not a hard rules file, a brief or a status file."""
	root = _root(path)
	if not root or not os.path.exists(path):
		return False
	parts = _parts(path, root)
	return (parts[0] == "docs" and parts[-1] != "hard-rules.md" and parts[1:2] not in (["rules"], ["agent-status"])
	        and not any("brief" in p for p in parts))


def _looked_up(command, cwd):
	"""(the project keys that the shell COMMAND asks a search tool about, "all": every one; those of the documents it reads)."""
	words = [shell_commands.plain(w) for w in command.words]
	if command.remote or not words:
		return set(), set()
	program = os.path.basename(words[0])
	base = command.cwd and shell_commands.plain(command.cwd) or cwd
	at = next((i for i, w in enumerate(words) if os.path.basename(w) in SEARCH_TOOLS), None)
	if at is not None and (at == 0 or program.lower().startswith("py")):
		rest = words[at + 1:]
		tool = os.path.join(base, os.path.expanduser(words[at]))
		if not QUERIES & set(rest) or "--help" in rest or "-h" in rest or not os.path.isfile(tool):
			return set(), set()
		named = [w.split("=", 1)[1] for w in rest if w.startswith("--project=")]
		named += [rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "--project"]
		projects = home.PROJECTS
		return {named[-1] if named else projects and (projects.selected or projects.of(base)) or "home"}, set()
	files = [*_operands(program, words[1:]), shell_commands.plain(command.reads)] if program in READERS else []
	found = [os.path.join(base, os.path.expanduser(w)) for w in files if w]
	return set(), {_project(path) for path in found if _is_document(path)}


def _operands(program, args):
	"""The words of ARGS that PROGRAM opens as files. In doubt none or fewer: the refusal names a search that always works."""
	files, rest, pattern, args = [], False, program in PATTERNS, iter(args)
	for word in args:
		if rest or not word.startswith("-") or word == "-":
			files.append(word)
		elif word == "--":
			rest = True
		elif word.startswith("--"):
			if word.split("=")[0] in ("--regexp", "--file"):
				pattern = False
			if "=" not in word and word != "--color":
				next(args, None)	# may take the next word
		elif not (word[1] in "ABCm" and word[2:].isdigit()):
			for at, letter in enumerate(word[1:], 1):
				if letter in VALUES.get(program, ""):
					pattern = pattern and letter not in ("f" if program == "awk" else "ef")	# the pattern came with the option
					if at == len(word) - 1:
						next(args, None)
					break
				if program in PATTERNS and letter not in FLAGS[program]:
					return []
	return files[1:] if pattern else files


def _read_before(P, transcript, native):
	"""The projects whose documents the agent's own transcript read. No transcript: none. One that cannot be read raises."""
	paths = P.transcript_read_paths(os.path.expanduser(transcript), native) if transcript else []
	found = [os.path.join(home.REPO, path) for path in paths if path]
	return {_project(path) for path in found if _is_document(path)}


def _search_dir(path):
	"""Folder of the search tools as the refusal names them: relative at the home, the full path for another project."""
	key = home.PROJECTS.on_disk(path) if home.PROJECTS else None
	return PC.posix_path(home.KIT_DIR) if key and key != "home" else home.KIT_REL
