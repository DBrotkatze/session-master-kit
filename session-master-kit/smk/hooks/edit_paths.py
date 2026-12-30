"""The files that an edit call names: one reading of them for the safety checks and for the syntax check."""
import os
import re
import sys

from smk.base import platform_compat as PC


def _input(data):
	"""The tool input of the call DATA; an empty dict when the host sent something else (a list, a text)."""
	inp = data.get("tool_input")
	return inp if isinstance(inp, dict) else {}


def call_text():
	"""Keep undecodable bytes visible to the path checks, including when the hook server replaces them on text reads."""
	raw = getattr(sys.stdin, "buffer", sys.stdin).read()
	return raw.decode("utf-8", "surrogateescape") if isinstance(raw, bytes) else raw


def invalid_text(data):
	"""Check the original fields before path resolution can remove a component or replace a character."""
	inp = _input(data)
	tool = data.get("tool_name")
	fields = ["cwd", "workdir", "file_path", "path", "notebook_path", "command", "patch"]
	if tool in ("apply_patch", "Edit", "Write", "MultiEdit"):
		fields.append("input")
	for name, value in [("cwd", data.get("cwd"))] + [(key, inp.get(key)) for key in fields]:
		if value is None:
			continue
		if not isinstance(value, str) and not isinstance(tool, str):
			continue
		words = value if name == "command" and isinstance(value, list) else (value,)
		try:
			for word in words:
				word.encode("utf-8")
			continue
		except (AttributeError, UnicodeError):
			print("BLOCKED: %s is not valid UTF-8 text. Send the text again as valid UTF-8." % name, file=sys.stderr)
			return True
	return False


def cwd(data, repo):
	"""The folder that relative tool paths of DATA start from: the host's real working directory, anchored at REPO."""
	inp = _input(data)
	folder = inp.get("workdir") or inp.get("cwd") or ""
	base = data.get("cwd") or ("" if folder else os.getcwd())	# without the folder of the call a relative one starts at REPO
	return os.path.realpath(os.path.join(repo, base, folder)) if isinstance(base, str) and isinstance(folder, str) else repo


def targets(data, repo):
	"""[(path, gone)] of the edit call DATA: its path and every file of its patch; gone = deleted, or the old place of a move."""
	inp = _input(data)
	path = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
	found = [[path, False]] if isinstance(path, str) and path else []
	patch = inp.get("patch") or inp.get("input") or inp.get("command")
	if isinstance(patch, str):
		for verb, name in re.findall(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$", patch, re.M):
			if verb == "Move to" and found:
				found[-1][1] = True
			found.append([name, verb == "Delete File"])
	base = cwd(data, repo)
	return [(os.path.join(base, PC.posix_path(name.strip())), gone) for name, gone in found]


_PATCHED = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$")


def _operations(patch):
	"""[(verb, path, old text, new text)] of the files that PATCH names, in its order. The texts are the lines of all hunks of the file; a move
	gives the texts of its file to the new place too."""
	out = []
	for line in patch.replace("\r\n", "\n").split("\n"):
		if found := _PATCHED.match(line):
			out.append((found[1], found[2].strip(), [], []))
		elif out and line[:1] in ("+", "-", " "):
			for texts in out[-2:] if out[-1][0] == "Move to" else out[-1:]:
				if line[0] != "+":
					texts[2].append(line[1:])
				if line[0] != "-":
					texts[3].append(line[1:])
	return [(verb, path, "\n".join(old), "\n".join(new)) for verb, path, old, new in out]


def calls(data, repo):
	"""The call DATA as a plugin's check sees it: one call per file of its patch, a new file and the target of a move as `Write` with the text,
	every other one as `Edit` with the old and the new text; any other call as it is. The folder that the tool itself names is the call's."""
	inp = _input(data)
	folder = {"cwd": cwd(data, repo)} if inp.get("workdir") or inp.get("cwd") else {}
	patch = next((inp[key] for key in ("patch", "input", "command") if isinstance(inp.get(key), str)), "")
	operations = _operations(patch) if data.get("tool_name") in ("Edit", "Write", "MultiEdit") else []
	if not operations:
		return [dict(data, **folder)]
	base = cwd(data, repo)
	place = lambda path: os.path.normpath(os.path.join(base, PC.posix_path(path)))
	path = inp.get("file_path")	# codex_patch.py asks once per file
	chosen = [one for one in operations if isinstance(path, str) and path and place(one[1]) == place(path)]
	out = []
	for verb, name, old, new in chosen or operations:
		tool = "Write" if verb in ("Add File", "Move to") else "Edit"
		texts = {"content": new} if tool == "Write" else {"old_string": old, "new_string": new}
		out.append(dict(data, tool_name=tool, tool_input=dict(inp, file_path=place(name), **texts), **folder))
	return out
