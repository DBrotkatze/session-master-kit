"""`.smk-ignore` in the top folder of a project: the files and folders which searches skip, written like a .gitignore.

The kit's indexes read it here; `rg` gets the same file with --ignore-file (smk/search/rg_ignore.py). A line that cannot be read is
skipped, a missing file skips nothing. As in `rg`, paths are matched byte by byte: `?` is one byte."""
import os
import re
import string

NAME = ".smk-ignore"
DEPTH = rb"(?:[^/]*+/)"	# one folder level
CLASSES = {"alnum": string.ascii_letters + string.digits, "alpha": string.ascii_letters, "blank": " \t",
           "cntrl": "".join(map(chr, range(32))) + "\x7f", "digit": string.digits, "graph": "".join(map(chr, range(33, 127))),
           "lower": string.ascii_lowercase, "print": "".join(map(chr, range(32, 127))), "punct": string.punctuation,
           "space": " \t\n\v\f\r", "upper": string.ascii_uppercase, "xdigit": string.hexdigits}


def _bytes(text):
	try:
		return text.encode("utf-8", "surrogateescape")
	except UnicodeEncodeError:	# a lone surrogate of a Windows name
		return text.encode("utf-8", "surrogatepass")


def _class(part, i):
	"""(regex of the [...] which starts before PART[i], the index after it), None when it is not closed; ValueError when it
	cannot be read. As in `rg`, a backslash in it is an ordinary character."""
	invert = part[i:i + 1] in ("!", "^")
	i += invert
	found, first = [], True
	while True:
		if i >= len(part):
			return None
		if part[i] == "]" and not first:
			break
		first = False
		named = re.compile(r"\[:([a-z]+):\]").match(part, i)
		if named:
			if named[1] not in CLASSES:
				raise ValueError("unknown class")
			found += [re.escape(_bytes(c)) for c in CLASSES[named[1]]]
			i = named.end()
			continue
		low = high = part[i:i + 1]
		i += 1
		if part[i:i + 1] == "-" and part[i + 1:i + 2] not in ("", "]"):
			high = part[i + 1]
			i += 2
		if ord(low) > ord(high):
			raise ValueError("bad range")
		low, high = _bytes(low), _bytes(high)
		if len(low) == 1 and len(high) == 1:
			found.append(re.escape(low) + (b"-" + re.escape(high) if high != low else b""))
		else:
			found += [re.escape(bytes((b,))) for b in low + high]
	return b"(?!/)[" + (b"^" if invert else b"") + b"".join(found) + b"]", i + 1


def _join(chunks, any_one):
	"""CHUNKS with any number of ANY_ONE between each two. Every gap but the last takes the first place which fits, so
	nothing is tried twice."""
	if len(chunks) == 1:
		return chunks[0]
	middle = b"".join(b"(?>" + any_one + b"*?" + chunk + b")" for chunk in chunks[1:-1])
	return chunks[0] + middle + any_one + b"*" + chunks[-1]


def _segment(part):
	"""The regex of one name of a path."""
	chunks, i = [b""], 0
	while i < len(part):
		char = part[i]
		i += 1
		if char == "*":
			chunks.append(b"")
		elif char == "?":
			chunks[-1] += b"[^/]"
		elif char == "[":
			found = _class(part, i)
			regex, i = found or (rb"\[", i)	# a `[` without its end is a `[`
			chunks[-1] += regex
		else:
			if char == "\\":
				if i == len(part):
					raise ValueError("trailing backslash")
				char = part[i]
				i += 1
			chunks[-1] += re.escape(_bytes(char))
	return _join(chunks, rb"[^/]")


def _translate(line):
	"""(negated, folders only, compiled pattern) of one line, None for a comment, an empty or a broken line.

	The pattern matches a path which ends in "/"."""
	line = line.rstrip("\r\n")
	while line.endswith(" ") and not line[:-1].endswith("\\"):	# a tab is part of the name
		line = line[:-1]
	if not line or line.startswith("#"):
		return None
	negated = line.startswith("!")
	if negated:
		line = line[1:]
	folders = line.endswith("/")
	line = line.rstrip("/")
	anchored = "/" in line
	parts = line.lstrip("/").split("/")
	if parts == [""]:
		return None
	if not anchored:
		parts.insert(0, "**")
	if parts[-1] == "**":	# everything inside, not the folder itself
		parts.append("*")
	try:
		chunks = [b""]
		for part in parts:
			if part == "**":
				chunks.append(b"")
			else:
				chunks[-1] += _segment(part) + b"/"
		return negated, folders, re.compile(_join(chunks, DEPTH), re.S)
	except (ValueError, re.error):
		return None


class Ignored:
	"""The patterns of one file. `search` has the shape of a compiled exclusion pattern: a folder ends in "/"."""

	def __init__(self, rules):
		self.rules = rules
		self.folders = {}

	def _matches(self, path, folder):
		subject = _bytes(path + "/")
		for negated, folders, pattern in reversed(self.rules):
			if (folder or not folders) and pattern.fullmatch(subject):
				return not negated
		return False

	def _folder(self, path):
		found = self.folders.get(path)
		if found is None:
			head = path.rpartition("/")[0]
			found = self.folders[path] = bool(head and self._folder(head)) or self._matches(path, True)
		return found

	def search(self, path):
		"""True when PATH (project-relative, forward slashes) or a folder above it is skipped."""
		if path.endswith("/"):
			return self._folder(path[:-1])
		head = path.rpartition("/")[0]
		return bool(head and self._folder(head)) or self._matches(path, False)


def excludes(top):
	"""[the patterns of TOP's .smk-ignore], or [] when there is nothing to skip."""
	path = os.path.join(top, NAME)
	if not os.path.isfile(path):	# a project without the file opens nothing
		return []
	try:
		with open(path, encoding="utf-8-sig", errors="surrogateescape") as f:
			rules = [rule for rule in map(_translate, f) if rule]
	except OSError:
		return []
	return [Ignored(rules)] if rules else []


def skipper(root, copy=None):
	"""A function which is True when the .smk-ignore skips a path relative to ROOT.

	ROOT is the project, or the folder of COPY (copy_index.Copy): the file and the paths of the project count then."""
	found, lead = excludes(copy.main if copy else root), copy.lead if copy else ""
	return lambda rel: any(one.search(lead + rel) for one in found)
