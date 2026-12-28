"""Answers of the page's saves by request id: a save that is sent again is not written twice. The id is recorded before the write
and the answer after it, in a file of the state folder, so both hold after a restart."""
import contextlib
import hashlib
import json
import os
import re
import threading
import time

from smk.dashboard import api_core
from smk.dashboard import shared


ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
KEEP = 200
KEEP_SECONDS = 86400
KEEP_CHARS = 1 << 20	# of all kept answers together
_LOCK = threading.Lock()
# The file holds {id: [time, mark, status, answer]}; status None = no answer recorded
# Under this key, which is no id: [time of the newest dropped record]. An unknown save first sent before it may have been written.
_FLOOR = ""


def _path():
	return os.path.join(shared.M.STATE, "dashboard-receipts.json")


def _rows():
	"""The records of this state folder, as the file has them now (another listener writes it too); call under _locked."""
	try:
		with open(_path(), encoding="utf-8") as f:
			return dict(json.load(f))
	except FileNotFoundError:
		return {}
	except OSError as ex:	# not readable now: the file is kept and nothing is accepted
		raise api_core.ApiError(503, "busy", "The saved requests cannot be read (%s). Nothing was written; try again." % ex.strerror)
	except (ValueError, TypeError):
		return {_FLOOR: [time.time()]}	# what was kept is unknown


@contextlib.contextmanager
def _locked():
	"""One reader and writer of the file at a time, across threads and processes."""
	with _LOCK:
		sf = shared.PC.state_files()
		with sf.locked(_path(), sf.HOOK_WAIT, suffix=".flock"):
			yield


def _store(rows):
	"""Drop old and surplus records and write the file; False when it cannot be written."""
	now, chars, kept = time.time(), 0, 0
	floor = rows.pop(_FLOOR, [0])[0]
	for rid, row in sorted(rows.items(), key=lambda item: item[1][0], reverse=True):
		chars += len(row[3] or "")
		kept += 1
		if kept > KEEP or chars > KEEP_CHARS or now - row[0] > KEEP_SECONDS:
			del rows[rid]
			floor = max(floor, row[0])
	if floor:
		rows[_FLOOR] = [floor]
	temp = "%s.%d.tmp" % (_path(), os.getpid())
	try:
		with open(temp, "w", encoding="utf-8") as f:
			json.dump(rows, f)
		shared.P.replace_retry(temp, _path())
	except OSError:
		return False
	return True


def mark(method, route, body):
	"""What the id stands for."""
	return hashlib.sha256(json.dumps([method, route, body], sort_keys=True).encode("utf-8")).hexdigest()


def begin(rid, what, age=0):
	"""Record RID before its write and return None; return (status, data) of an earlier answered one. 409 for an id of another
	request, for one whose outcome was not recorded and for an unknown one first sent, AGE seconds ago, before a dropped record."""
	with _locked():
		rows = _rows()
		row = rows.get(rid)
		if row is None:
			if age > 0 and time.time() - age <= rows.get(_FLOOR, [0])[0]:
				raise api_core.ApiError(409, "outcome_unknown", "Save outcome unknown. Reload, check the latest items, then send again.")
			rows[rid] = [time.time(), what, None, None]
			if not _store(rows):	# without its record a second try would write again
				raise api_core.ApiError(503, "busy", "The save cannot be recorded. Nothing was written; try again.")
			return None
	if row[1] != what:
		raise api_core.ApiError(409, "conflict", "This request id belongs to another save.")
	if row[2] is None:
		raise api_core.ApiError(409, "outcome_unknown", "Save outcome unknown. Check the latest items before sending again.")
	return row[2], json.loads(row[3])


def done(rid, status, data):
	"""Keep the answer of RID."""
	with _locked():
		try:
			rows = _rows()
		except api_core.ApiError:
			return	# the write is made; the id stays without an answer
		if rid in rows:
			rows[rid][2:] = status, api_core.encode_json(data).decode("ascii")
			_store(rows)


def drop(rid):
	"""Forget RID: nothing was written."""
	with _locked():
		try:
			rows = _rows()
		except api_core.ApiError:
			return
		if rows.pop(rid, None) is not None:
			_store(rows)
