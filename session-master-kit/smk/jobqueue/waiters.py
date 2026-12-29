"""Who waits for a reservation of the job queue, and whether that process still lives. A waiter is known by its computer and process
namespace, process id and start time; whether one elsewhere (another computer or namespace that shares the queue folder) lives, tells
the file it touches while it waits."""
import os
import socket
import time
import zlib

from smk.base import platform_compat as PC

BEAT_SECONDS = 45.0	# a waiter elsewhere is gone when its file stood still this long while this process watched
_SEEN = {}	# beat file -> (its modification time, when this process first saw that one, when it last looked)


def here():
	try:
		space = os.readlink("/proc/self/ns/pid")
	except OSError:
		space = ""
	return socket.gethostname() + " " + space


def me():
	return {"pid": os.getpid(), "start": PC.lock_process_start(os.getpid()), "host": here()}


def _same(a, b):
	"""True when both are one process: a process id alone is taken again, and exists once in every namespace."""
	return a["pid"] == b["pid"] and a.get("start") == b.get("start") and (a.get("host") or here()) == (b.get("host") or here())


def beat_file(log, waiter):
	"""The file the WAITER of the job with the log LOG touches."""
	return "%s.beat-%08x-%d" % (log, zlib.crc32((waiter.get("host") or here()).encode("utf-8", "replace")), waiter["pid"])


def gone(waiter, log):
	"""True only when the waiter surely has ended; unknown is alive."""
	if waiter.get("host") in (None, here()):
		if PC.pid_alive(waiter["pid"]) is False or PC.pid_zombie(waiter["pid"]):
			return True
		start = PC.lock_process_start(waiter["pid"])
		return bool(waiter.get("start") and start is not None and start != waiter["start"])
	path = beat_file(log, waiter)
	try:
		stamp = os.stat(path).st_mtime_ns
	except OSError:
		stamp = None
	now = time.monotonic()	# the sleep of this computer does not count
	for old in [p for p, row in _SEEN.items() if now - row[2] > 20 * BEAT_SECONDS]:	# nobody asks for these any more
		del _SEEN[old]
	seen = _SEEN.get(path)
	since = seen[1] if seen and seen[0] == stamp else now
	_SEEN[path] = (stamp, since, now)
	return now - since >= BEAT_SECONDS


def add(job, waiter, log):
	"""WAITER waits for JOB too; earlier ones that live stay counted."""
	earlier = [w for w in [*(job.get("others") or ()), job.get("waiter")] if w and not _same(w, waiter) and not gone(w, log)]
	job.update(waiter=waiter, others=earlier)


def clear(job):
	"""Nobody waits for JOB: those who did were told its end."""
	job.update(waiter=None, others=[])


def abandoned(job, log):
	"""True when JOB was waited for and nobody who did lives."""
	return bool(job.get("waiter")) and all(gone(w, log) for w in [job["waiter"], *(job.get("others") or ())])
