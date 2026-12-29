"""Results a long-running reader (the dashboard) keeps between requests while the files behind them are unchanged.

Only inside `on()`: a command reads once and ends, and keeps nothing. Callers copy what they change.
"""
import hashlib
import json
import marshal
import os
import threading
import time
import zlib
from contextlib import contextmanager
from contextvars import ContextVar

_ON = ContextVar("reuse_on", default=False)
_KEPT = {}	# name -> (state, computed at, value)
_LOCKS = {}	# name -> lock: requests that come at the same time share one computation


@contextmanager
def on():
	"""Within this block `kept` reuses results."""
	token = _ON.set(True)
	try:
		yield
	finally:
		_ON.reset(token)


def active():
	"""Whether the caller is within `on()`."""
	return _ON.get()


def stamp(*paths):
	"""Inode, size and modification time of each of PATHS, None for a missing one."""
	out = []
	for path in paths:
		try:
			s = os.stat(path)
			out.append((s.st_ino, s.st_size, s.st_mtime_ns))
		except OSError:
			out.append(None)
	return tuple(out)


def kept(name, state, compute, max_age=None):
	"""compute() of the first call for NAME, again when STATE differs or the value is MAX_AGE seconds old. Outside `on()`: compute()."""
	if not _ON.get():
		return compute()
	with _LOCKS.setdefault(name, threading.RLock()):
		hit = _KEPT.get(name)
		if hit is None or hit[0] != state or max_age is not None and time.monotonic() - hit[1] >= max_age:
			start = time.monotonic()
			hit = _KEPT[name] = (state, start, compute())
		return hit[2]


# Fields of a statistics row that are large and read by few reports: kept packed, read through `field`.
PACKED = ("targets", "biggest", "start_requests", "restarts")


def field(row, name):
	"""row.get(NAME), unpacked when the row comes from `jsonl_rows` with this field packed."""
	value = row.get(name)
	return marshal.loads(zlib.decompress(value)) if type(value) is bytes else value


def _packed(raw):
	"""The JSON object of the line RAW with its PACKED fields packed; None when the line holds none."""
	try:
		row = json.loads(raw.strip().decode("utf-8"))
	except (ValueError, RecursionError):
		return None
	if not isinstance(row, dict):
		return None
	for name in PACKED:
		if row.get(name):
			row[name] = zlib.compress(marshal.dumps(row[name]), 1)
	return row


def jsonl_rows(path):
	"""The JSON objects of the JSONL file PATH, large fields packed (see `field`), kept while the file is unchanged. When the part read
	before is still the same, only the lines behind it are parsed; after a rewrite, only the lines that were not there before.
	OSError when unreadable. Callers copy what they change."""
	name = ("jsonl-rows", path)

	def read():
		"""Parse the appended lines, or the whole file when the part read before changed."""
		with open(path, "rb") as f:
			old = _KEPT.get(name)
			offset, digest, rows, keys, before = 0, hashlib.sha1(), [], [], {}
			if old:
				seen, hashed, found, marks = old[2][0]
				check, left = hashlib.sha1(), seen
				while left and (chunk := f.read(min(left, 1 << 20))):
					check.update(chunk)
					left -= len(chunk)
				if check.digest() == hashed.digest():	# what was read before is unchanged, byte for byte
					offset, digest, rows, keys = seen, check, list(found), list(marks)
				else:	# rewritten: a line that is unchanged, wherever it stands now, keeps its row
					for mark, row in zip(marks, found):
						before.setdefault(mark, []).append(row)
			f.seek(offset)
			tail = None
			for raw in f:
				if not raw.endswith(b"\n"):
					tail = _packed(raw)	# a line still being written: shown, read again next time
					break
				mark = len(raw), hashlib.sha256(raw).digest()
				same = before.get(mark)
				row = same.pop() if same else _packed(raw)
				offset += len(raw)
				digest.update(raw)
				if row is not None:
					rows.append(row)
					keys.append(mark)
		return (offset, digest, rows, keys), rows if tail is None else rows + [tail]

	return kept(name, stamp(path), read)[1]
