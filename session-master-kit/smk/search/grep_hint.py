"""After a broad grep for a name of the code index: the matching index command (advice only).

At most once per name and three times per session (marker files); plain text, logs and docs get no hint."""
import os
import re
import shlex

SESSION_HINTS = 3
NAME = re.compile(r"(?:(class|interface|enum|extends|implements|new|def|func|fun)\s+|(::|\.))?([A-Za-z_][A-Za-z0-9_]{3,})(\(|\b)?$")
PLAIN = re.compile(r"(?:\\b|\\<|\\>|\^|\$|\\s[*+]?|\[\[:space:\]\][*+]?)")
NOT_CODE = re.compile(r"\.(?:log|jsonl|md|txt|json|csv|out|xml|html)\b|(?:^|[/\s=])(?:docs?|logs?)(?:/|$)", re.I)
CALLABLE = ("method", "function", "ctor")
COPY = os.path.join(".state", "search", "copy.json")	# in the top folder of a working copy that has an index of its own


def wanted(pattern):
	"""[(identifier, query command)] a grep PATTERN asks for: `def` for a declaration, `callers` for a call, `hier` for a base class, else
	`refs`; empty when any of its alternatives is plain text."""
	out = []
	for part in re.split(r"\\?\|", pattern):
		part = PLAIN.sub(lambda m: " " if m[0].startswith(("\\s", "[[")) else "", part).replace("\\.", ".").replace("\\(", "(").strip()
		match = NAME.match(part.strip(") ") if part.endswith(")") else part.lstrip("( "))
		if not match:
			return []
		word, dot, name, call = match.groups()
		out.append((name, "hier" if word in ("extends", "implements") else "def" if word and word != "new"
		             else "callers" if word or dot or call == "(" else "refs"))
	return out


def query(pattern):
	"""The arguments of code-search.py that answer PATTERN by its form alone, or ""."""
	found = wanted(pattern)
	verbs = {verb for _, verb in found}
	verb = verbs.pop() if len(verbs) == 1 else "refs"
	names = list(dict.fromkeys(name for name, _ in found))[:1 if verb == "hier" else 3]
	return " ".join([verb, *names]) if names else ""


def copy_of(path):
	"""The working copy with an index of its own that holds PATH, or ""."""
	folder = os.path.abspath(path)
	while os.path.dirname(folder) != folder:
		if os.path.isfile(os.path.join(folder, COPY)):
			return folder
		folder = os.path.dirname(folder)
	return ""


def searches(tool, tool_input, cwd):
	"""(pattern, searched paths) of each broad code search in one tool call."""
	if tool == "Grep":
		path = tool_input.get("path") or "."
		text = " ".join(str(tool_input.get(k) or "") for k in ("glob", "type"))
		if not os.path.isfile(os.path.join(cwd, path)) and not NOT_CODE.search(path + " " + text):
			yield str(tool_input.get("pattern") or ""), [path]
		return
	command = tool_input.get("command") or tool_input.get("cmd")
	if not command or not ("grep" in str(command) or "rg " in str(command)):
		return
	from smk.search import grep_words, index_use
	for kind, exe, args in index_use.shell_calls(command):
		if kind != "greps" or exe not in ("rg", "grep", "egrep", "fgrep"):
			continue
		search = grep_words.read(exe, args)
		if not grep_words.recursive(exe, search) or grep_words.lists_only(search) or any(NOT_CODE.search(g) for g in search.globs):
			continue
		pattern, paths = "|".join(search.patterns), search.paths or ["."]
		if pattern and not any(NOT_CODE.search(p) or os.path.isfile(os.path.join(cwd, p)) for p in paths):
			yield pattern, paths


def _claim(state, sid, name):
	"""True when this session may get the hint for NAME: not yet given, and fewer than SESSION_HINTS so far."""
	folder = os.path.join(state, "index-hints")
	lead = re.sub(r"[^A-Za-z0-9-]", "_", sid)[-48:] + "-name-"
	os.makedirs(folder, exist_ok=True)
	if sum(entry.startswith(lead) for entry in os.listdir(folder)) >= SESSION_HINTS:
		return False
	try:
		with open(os.path.join(folder, lead + name), "x"):
			pass
	except FileExistsError:
		return False
	if sum(entry.startswith(lead) for entry in os.listdir(folder)) <= SESSION_HINTS:
		return True
	os.remove(os.path.join(folder, lead + name))	# a parallel call took the last place
	return False


def hint(data, tool, tool_input, state, database, search_dir):
	"""The hint text for one tool call, or "". DATABASE() is the path of the code index; it is asked only for a broad grep."""
	sid = str(data.get("session_id") or data.get("transcript_path") or "")
	if not sid or tool not in ("Bash", "Grep") or not isinstance(tool_input, dict):
		return ""
	cwd = data.get("cwd") or os.getcwd()
	asked = {}
	for pattern, paths in searches(tool, tool_input, cwd):
		for name, verb in wanted(pattern):
			asked.setdefault(name, (verb, paths[0]))
	if not asked:
		return ""
	path = database()
	if not os.path.isfile(path):
		return ""
	import sqlite3
	from urllib.parse import quote	# urllib.request costs some 20 ms to import
	db = sqlite3.connect("file:" + quote(os.path.abspath(path).replace(os.sep, "/"), safe="/:") + "?mode=ro", uri=True, timeout=0)
	try:
		for name, (verb, where) in asked.items():
			kinds = {kind for kind, in db.execute("select distinct kind from sym where name=?", (name,))}
			if not kinds & {"class", *CALLABLE} or not _claim(state, sid, name):
				continue
			what, verbs = ("class", ("def", "uses", "hier", "refs")) if "class" in kinds else ("method", ("def", "callers", "tree", "refs"))
			first = verb if verb in verbs else "def"
			copy = copy_of(os.path.join(cwd, where))
			return (f"HINT: {name} is a {what} in the code index: " + (f"SESSION_MASTER_SEARCH_COPY={shlex.quote(copy)} " if copy else "")
			        + f"python3 -I {shlex.quote(search_dir.rstrip('/') + '/code-search.py')} {first} {name} (also {', '.join(v for v in verbs if v != first)}"
			        + ("" if copy else "; in a working copy set SESSION_MASTER_SEARCH_COPY to its top folder") + ")")
	finally:
		db.close()
	return ""
