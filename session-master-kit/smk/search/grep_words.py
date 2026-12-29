"""What a grep or rg command looks for, where, and in which files: its options read with their values."""
import re
from collections import namedtuple

# The short options that take a value, and the long ones that take it as the next word
SHORT = {"rg": "ABCEMTdefgjmrt", "grep": "ABCDdefm"}
LONG = {"rg": frozenset("after-context before-context context max-count glob iglob type type-not type-add type-clear regexp file max-depth maxdepth "
                        "max-filesize max-columns threads encoding engine replace sort sortr color colors context-separator path-separator pre "
                        "pre-glob dfa-size-limit regex-size-limit ignore-file field-match-separator field-context-separator".split()),
        "grep": frozenset("after-context before-context context max-count regexp file include exclude exclude-dir exclude-from binary-files "
                          "devices directories label".split())}
MEANING = {"e": "regexp", "f": "file", "g": "glob", "iglob": "glob", "include": "glob", "t": "type", "r": "recursive", "R": "recursive",
           "dereference-recursive": "recursive", "V": "version"}
PROSE = re.compile(r"(?:\.|\b)(?:md|markdown|rst|adoc|txt)\b", re.I)

# patterns: the expressions looked for; paths: files and folders; globs: file name patterns and types that select files; options: names of all
# options; from_file: the patterns come from a file
Search = namedtuple("Search", "patterns paths globs options from_file")


def read(exe, args):
	"""The Search of the program EXE (rg or a grep) with the words ARGS."""
	tool = "rg" if exe == "rg" else "grep"
	given, words, globs, options = [], [], [], set()
	rest = iter(args)
	for arg in rest:
		if arg == "--":
			words.extend(rest)
		elif arg.startswith("--"):
			name, equals, value = arg[2:].partition("=")
			if not equals and name in LONG[tool]:
				value = next(rest, "")
			if name == "directories" and value == "recurse":
				options.add("recursive")
			_option(name, value, given, globs, options)
		elif arg.startswith("-") and len(arg) > 1:
			for at, letter in enumerate(arg[1:], 2):
				if letter in SHORT[tool]:
					value = arg[at:] or next(rest, "")
					_option(MEANING.get(letter, letter) if letter not in "rR" else letter, value, given, globs, options)
					if tool == "grep" and letter == "d" and value == "recurse":
						options.add("recursive")
					break
				if tool == "rg" and letter == "h":	# help; for grep: no file names
					letter = "help"
				_option(MEANING.get(letter, letter), "", given, globs, options)
		else:
			words.append(arg)
	patterns = given or ([] if "file" in options else words[:1])
	return Search(patterns, words if given or "file" in options else words[1:], [g for g in globs if g and g[0] != "!"], options, "file" in options)


def _option(name, value, given, globs, options):
	"""Take one option NAME with its VALUE."""
	name = MEANING.get(name, name)
	options.add(name)
	if name == "regexp":
		given.append(value)
	elif name == "glob":
		globs.append(value)
	elif name == "type":
		globs.append("*." + value)


def recursive(exe, search):
	"""True when the program searches folders."""
	return exe == "rg" or exe in ("grep", "egrep", "fgrep") and "recursive" in search.options


def lists_only(search):
	"""True for a call that searches nothing (help, version, file list)."""
	return bool({"files", "help", "version"} & search.options)
