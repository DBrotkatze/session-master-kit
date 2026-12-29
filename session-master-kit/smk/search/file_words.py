"""Which indexed files can contain a name, so that a search for all its places need not read every file.

One row per file: a set of bits made from the ASCII words of its text, with the content stamp of that text. A missing bit proves
that the word is not in the text; a set bit proves nothing (the file is read). A file is left out only while the disk still shows
exactly the state recorded when that text was read (see catalog.Snapshot): anything else is read as if there were no row."""
import hashlib
import os
import re
import sqlite3
from functools import lru_cache

from smk.base import platform_compat as PC
from smk.readers.scan import mask

SCHEMA = "create table if not exists file_words(path text primary key, stamp text, bits blob);"
WORD = re.compile(r"[A-Za-z0-9_]+")	# ASCII only: does not depend on the Unicode tables of the Python that made the index
BYTES_PER_WORD = 2
PROBES = 4
# One statement, so words, stamp and disk state come from one snapshot whatever a writer does meanwhile.
ROWS = ("select f.path, w.bits, s.state from files f left join file_words w on w.path=f.path and w.stamp=f.stamp "
        "left join file_state s on s.key=f.path and s.stamp=f.stamp order by f.path")


def _probe(word):
	"""Start and step of the bit positions of WORD."""
	digest = hashlib.blake2b(word.encode("ascii"), digest_size=8).digest()
	return int.from_bytes(digest[:4], "little"), int.from_bytes(digest[4:], "little") | 1


@lru_cache(maxsize=128)
def _joins_words(syntax):
	"""True when a comment or string marker of SYNTAX holds a word character: blanking it can end a word early."""
	marks = [*syntax.lines, *(m for b in syntax.blocks for m in (b.start, b.end)), *(q.mark for q in syntax.quotes)]
	return any(WORD.search(m) for m in marks)


def bits(text):
	"""The bit set of the words of TEXT; empty for a text without words."""
	words = set(WORD.findall(text))
	data = bytearray(len(words) * BYTES_PER_WORD)
	size = len(data) * 8
	for word in words:
		start, step = _probe(word)
		for i in range(PROBES):
			at = (start + i * step) % size
			data[at >> 3] |= 1 << (at & 7)
	return bytes(data)


def record(c, path, stamp, text, syntax=None):
	"""Store the words of TEXT, the content STAMP of PATH. SYNTAX: searches also look at the text without comments and strings."""
	if syntax and _joins_words(syntax):
		text += "\n" + mask(text, syntax)
	c.execute("insert or replace into file_words values(?,?,?)", (path, stamp, bits(text)))


def drop(c, path):
	"""Forget the words of PATH."""
	c.execute("delete from file_words where path=?", (path,))


def _may_hold(data, probes):
	"""False when one of the words behind PROBES is certainly not in the text of the bit set DATA."""
	size = len(data) * 8
	for start, step in probes:
		for i in range(PROBES):
			at = (start + i * step) % size
			if not data[at >> 3] >> (at & 7) & 1:
				return False
	return True


def candidates(c, root, name, always=()):
	"""The indexed paths, in order, whose file below ROOT can contain NAME (or one of a list of names) as a separate word, and those
	in ALWAYS.

	Windows keeps no time of the last change that a program cannot set back, so there every file stays a candidate."""
	asked = [[_probe(word) for word in dict.fromkeys(WORD.findall(one))] for one in ([name] if isinstance(name, str) else name)]
	try:
		rows = c.execute(ROWS).fetchall() if all(asked) and not PC.is_windows() else None
	except sqlite3.OperationalError:	# an index of an earlier kit that cannot be written
		rows = None
	if rows is None:
		return [path for path, in c.execute("select path from files order by path")]
	head, found = os.path.join(root, ""), []
	for path, data, state in rows:
		# other data than bits proves nothing
		if isinstance(data, bytes) and state and path not in always and not (data and any(_may_hold(data, probes) for probes in asked)):
			try:
				now = os.lstat(head + path)
				if (data or not now.st_size) and state.rpartition(":")[0] == f"{now.st_mtime_ns}:{now.st_ctime_ns}:{now.st_size}:{now.st_dev}:{now.st_ino}":
					continue
			except (OSError, ValueError):
				pass
		found.append(path)
	return found
