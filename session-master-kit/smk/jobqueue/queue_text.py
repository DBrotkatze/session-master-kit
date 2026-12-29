"""The queue file as text, for the queue service: it reads and writes the file many times a minute, and most of its size is in jobs
that no longer change. A text read or written before is not parsed again, and a job that did not change is not encoded again.
The result is byte for byte that of json.loads and json.dumps. Beside the file each write notes which jobs are not finished
(<file>.live), so that a process which waits for a job need not read the queue."""
import hashlib
import json
import marshal
import os

from smk.base import platform_compat as PC

_ON = [False]
_READ = [None]	# (digest of the file's bytes, the parsed queue as marshal bytes)
_JOBS = {}	# job id -> (digest of the job, its JSON text)
FINAL = ("done", "failed", "cancelled")
_PLAIN = (str, int, float, bool, type(None))


def keep():
	"""This process lives long: keep what it reads and writes."""
	_ON[0] = True


def kept():
	return _ON[0]


def drop():
	"""Forget all that was kept."""
	_ON[0], _READ[0] = False, None
	_JOBS.clear()


def decode(raw):
	"""json.loads of the bytes RAW; a copy of the last result when the bytes are the same."""
	if not _ON[0]:
		return json.loads(raw.decode("utf-8"))
	digest, last = hashlib.sha1(raw).digest(), _READ[0]
	if last and last[0] == digest:
		return marshal.loads(last[1])
	data = json.loads(raw.decode("utf-8"))
	_READ[0] = digest, marshal.dumps(data)
	return data


_KEY_BYTES = 2048


def _job(job):
	"""json.dumps(JOB), from the last time when the job is the same."""
	number, key = job.get("id"), marshal.dumps(job, 2)
	if len(key) > _KEY_BYTES:	# a large job: its digest, not its bytes, is kept
		key = ("sha1", hashlib.sha1(key).digest())
	last = _JOBS.get(number)
	if not last or last[0] != key:
		last = _JOBS[number] = key, json.dumps(job)
	return last[1]


def encode(state):
	"""json.dumps(STATE)."""
	jobs = state.get("jobs")
	if not _ON[0] or type(jobs) is not list or not all(type(j) is dict and type(j.get("id")) in _PLAIN for j in jobs) or not all(
	        type(k) is str for k in state):
		return json.dumps(state)
	text = "{%s}" % ", ".join("%s: %s" % (json.dumps(k), "[%s]" % ", ".join(map(_job, v)) if k == "jobs" else json.dumps(v))
	                          for k, v in state.items())
	for number in set(_JOBS) - {j.get("id") for j in jobs}:
		del _JOBS[number]
	return text


def _plain(value):
	"""True when a parse of the text of VALUE gives VALUE back, types included (no tuple, no key that is not text)."""
	kind = type(value)
	if kind is dict:
		return all(type(k) is str and (type(v) in _PLAIN or _plain(v)) for k, v in value.items())
	if kind is list:
		return all(type(v) in _PLAIN or _plain(v) for v in value)
	return kind in _PLAIN


def load(name, prepared):
	"""PREPARED(the queue of the file NAME), None without one. The bytes are read each time and parsed only when they changed."""
	status, state, _ = PC.state_files().load_json(name, dict, decode)
	return prepared(state) if status == "ok" and isinstance(state.get("jobs"), list) else None


def written(name, state, text):
	"""TEXT, made of STATE, is the file NAME now: not parsed again when a parse would give STATE."""
	if _ON[0] and _plain(state):
		_READ[0] = hashlib.sha1(text.encode("utf-8")).digest(), marshal.dumps(state, 2)	# version 2 shares no list, as a parse
	_note_live(name, state)


def mark(name):
	"""What tells one content of the file NAME from the next: every write replaces it, and the last
	value tells a write in place which kept size and time. None without the file."""
	try:
		st = os.stat(name)
	except OSError:
		return None
	return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _note_live(name, state):
	"""Under the lock: note beside NAME, just written, which jobs of STATE are not finished. A failure is no failed write."""
	try:
		ids = [j.get("id") for j in state["jobs"] if j.get("state") not in FINAL]
		text = json.dumps({"of": mark(name), "ids": ids})
		PC.state_files().write_file(name + ".live", text, fsync=False, mode=0o600)
	except (OSError, KeyError, TypeError, AttributeError):	# the waiter then reads the queue itself
		pass


def unfinished(name, number, seen=None):
	"""The mark of the file NAME when job NUMBER is known to be unfinished in it without reading the file: it is the file of
	mark SEEN, or its note says so. None: read the queue."""
	now = mark(name)
	if now is None or now == seen:
		return now
	try:
		with open(name + ".live", encoding="utf-8") as f:
			note = json.load(f)
		if note["of"] == now and number in note["ids"]:
			return now
	except (OSError, ValueError, KeyError, TypeError):
		pass
	return None


class Codec:
	"""The queue file for state_files.update_json."""
	decode, encode, written = staticmethod(decode), staticmethod(encode), staticmethod(written)
