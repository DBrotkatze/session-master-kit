"""What the queue's machine part (agent.py) keeps clean: its file cache and the work a job started elsewhere. Sent before agent.py
over the same connection. Standard library only, no imports of the kit."""
import calendar
import ctypes
import os
import re
import shutil
import signal
import struct
import subprocess
import time

FRESH = 600	# seconds: a file asked for this lately may belong to a copy under way
NEAR = 0.1	# seconds: the ages of processes are not known closer


def prune_cache(work, cache, days, free_gb=None, cache_gb=None, pinned=()):
	"""Remove cached files not used for DAYS, then the least recently used until the cache holds at most CACHE_GB (else a quarter
	of the disk of WORK) and, with FREE_GB, until that much is free. PINNED names and files used in the last FRESH seconds stay."""
	old, fresh = time.time() - days * 86400, time.time() - FRESH
	cap = (cache_gb if cache_gb and cache_gb > 0 else shutil.disk_usage(work).total / 2 ** 30 / 4) * 2 ** 30
	rows, total = [], 0
	for entry in os.scandir(cache):
		try:
			found = entry.stat()
			if found.st_mtime < old and entry.name not in pinned:
				os.remove(entry.path)
				continue
		except FileNotFoundError:	# another cleaner of a shared folder was first
			continue
		total += found.st_size
		if entry.name not in pinned:
			rows.append((found.st_mtime, entry.path, found.st_size))
	removed = 0
	for used_at, path, size in sorted(rows):
		if used_at > fresh:
			break
		if total <= cap and (not free_gb or removed % 100 == 0 and shutil.disk_usage(work).free >= free_gb * 2 ** 30):
			break
		try:
			os.remove(path)
		except FileNotFoundError:
			pass
		total -= size
		removed += 1


def _mac_start():
	"""A function that gives the start of a process of this user on macOS to the microsecond, None for another's."""
	try:
		ask = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
	except (OSError, AttributeError):
		return lambda pid: None
	size = 136	# struct proc_bsdinfo; the start is its last two numbers

	def start(pid):
		room = ctypes.create_string_buffer(size)
		if ask(pid, 3, ctypes.c_uint64(0), room, size) != size:	# 3: PROC_PIDTBSDINFO
			return None
		seconds, micro = struct.unpack_from("<QQ", room, size - 16)
		return seconds + micro / 1e6
	return start


def _processes(only=None):
	"""{pid: (ppid, pgid, seconds since its start, start)} of all processes that have not ended, or of the process ONLY. Two looks give the
	same start for one process, and different ones for two that have its number one after the other."""
	found = {}
	if os.path.exists("/proc/self/stat"):	# also where no ps is installed
		tick = os.sysconf("SC_CLK_TCK")
		with open("/proc/uptime") as f:
			up = float(f.read().split()[0])
		for name in filter(str.isdigit, os.listdir("/proc")) if only is None else [str(only)]:
			try:
				with open("/proc/%s/stat" % name, errors="replace") as f:	# a program names itself with any bytes
					words = f.read().rsplit(")", 1)[1].split()
			except (OSError, IndexError):
				continue
			if words[0] != "Z":
				start = int(words[19]) / tick
				found[int(name)] = (int(words[1]), int(words[2]), up - start, start)
		return found
	now, exact = time.time(), _mac_start()
	text = subprocess.run(["/bin/ps", *(["-A"] if only is None else ["-p", str(only)]), "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat=", "-o", "lstart="],
	                      capture_output=True, text=True, errors="replace", timeout=20, env={"LC_ALL": "C", "TZ": "UTC0"}).stdout
	for line in text.split("\n"):
		words = line.split()
		if len(words) == 9 and not words[3].startswith("Z"):
			start = exact(int(words[0])) or calendar.timegm(time.strptime(" ".join(words[4:]), "%a %b %d %H:%M:%S %Y"))
			found[int(words[0])] = (int(words[1]), int(words[2]), now - start, start)
	if only is None and not found:
		raise OSError("no process list")
	return found


def _number_taken(row):
	"""True when a process that has ended, but still has its number, leads the group of the process ROW and is not that process."""
	group, start = row[1], row[3]
	if os.path.exists("/proc/self/stat"):
		try:
			with open("/proc/%d/stat" % group, errors="replace") as f:
				words = f.read().rsplit(")", 1)[1].split()
		except FileNotFoundError:
			return False
		except (OSError, IndexError):
			return True
		return words[0] == "Z" and int(words[19]) / os.sysconf("SC_CLK_TCK") != start
	words = subprocess.run(["/bin/ps", "-p", str(group), "-o", "stat=", "-o", "lstart="], capture_output=True, text=True, errors="replace",
	                       timeout=20, env={"LC_ALL": "C", "TZ": "UTC0"}).stdout.split()
	return len(words) == 6 and words[0].startswith("Z") and calendar.timegm(time.strptime(" ".join(words[1:]), "%a %b %d %H:%M:%S %Y")) != int(start)


def _declared(rows, group, age, seen, slack=0):
	"""{pid: row} of the processes in GROUP when it is the group declared AGE seconds ago (or up to SLACK less); {} when nothing of that one is
	left; None when that cannot be told. A number is not given to a new process while a group has it: with a leader, or with a member, from
	before the declaration it is the declared one, with a younger leader it is not. It also is when a look before, {pid: start} SEEN, had one
	of them."""
	members = {pid: row for pid, row in rows.items() if row[1] == group}
	if any(row[2] >= age or seen.get(pid) == row[3] for pid, row in members.items()):
		return members
	return {} if not members or group in rows and rows[group][2] < age - slack - NEAR else None


def look_at(groups, seen, now=None, slack=0):
	"""{key: {pid: start}} of the declared GROUPS {key: seconds since its declaration} whose processes are proven to be the declared ones;
	SEEN is what the look before gave. A key is the group's number, with anything after "@". A group about which that cannot be told is
	not in the answer: what one look cannot tell is no proof for the next. NOW, SLACK: see end_named()."""
	later = _since(now)
	rows, found = _processes(), {}
	for name, age in groups.items():
		members = _declared(rows, int(name.split("@")[0]), age + later, _numbers(seen.get(name)), slack)
		if members:
			found[name] = {str(pid): row[3] for pid, row in members.items()}
	return found


def _numbers(seen):
	return {int(pid): start for pid, start in (seen or {}).items()}


def _since(now):
	"""The seconds from the time NOW of this machine to this moment."""
	return 0 if now is None else max(0.0, time.time() - now)


def _with_children(rows, members):
	"""MEMBERS {pid: row} and everything they started."""
	members = dict(members)
	while True:
		more = {pid: row for pid, row in rows.items() if row[0] in members and pid not in members}
		if not more:
			return members
		members.update(more)


def _handle(pid):
	"""A handle of the process PID that never means a later one with its number (Linux), or None."""
	try:
		return os.pidfd_open(pid)
	except (AttributeError, OSError):
		return None


def _signal(pid, row, number):
	"""Send the signal NUMBER to the process PID when it still is the one of ROW: the same start and the same group."""
	handle = _handle(pid)
	try:
		found = _processes(pid).get(pid)
		if found and (found[1], found[3]) == (row[1], row[3]):
			if handle is None:
				os.kill(pid, number)
			else:
				signal.pidfd_send_signal(handle, number)
	except OSError:
		pass
	finally:
		if handle is not None:
			os.close(handle)


def _of_group(group, age, grace, seen=None, slack=0):
	"""End the process group GROUP that was declared AGE seconds ago (or up to SLACK less), and everything its processes started. SEEN: its
	processes at an earlier look. What is left and why, "" when nothing is."""
	rows = _processes()
	members = _declared(rows, group, age, _numbers(seen), slack) if group > 1 else {}
	if members is None:
		return "whether the process group %d is the declared one cannot be told" % group
	mine, pid = {0, 1}, os.getpid()
	while pid in rows and pid not in mine:	# never this program or what started it
		mine.add(pid)
		pid = rows[pid][0]

	def those(members):
		return {pid: row for pid, row in _with_children(rows, members).items() if pid not in mine}

	leader = {group: members[group]} if group in members else {}
	members, moved = those(members), {}
	for number in (15, 9):
		for pid, row in members.items():
			_signal(pid, row, number)
		end = time.monotonic() + grace
		while members:
			held = [row for row in members.values() if row[1] == group]	# proven to be of it and in the group at the last look
			rows = _processes()
			same = {pid: row for pid, row in members.items() if pid in rows and rows[pid][3] == row[3]}	# not another with its number
			members = {pid: rows[pid] for pid, row in same.items() if rows[pid][1] == row[1]}
			# what joined the group meanwhile: it is still the held one while a proven member is in it, or while no other process has its number
			if held and (any(row[1] == group for row in members.values()) or group not in rows and not _number_taken(leader.get(group, held[0]))):
				members.update((pid, row) for pid, row in rows.items() if row[1] == group)
			members = those(members)
			moved.update((pid, row) for pid, row in same.items() if pid not in members)
			if not members or time.monotonic() >= end:
				break
			time.sleep(0.1)
	moved = sorted(pid for pid, row in moved.items() if pid in rows and rows[pid][3] == row[3])
	left = [("processes %s stay" % ", ".join(map(str, sorted(members)))) if members else "",
	        ("processes %s stay: now in another group" % ", ".join(map(str, moved))) if moved else ""]
	return "; ".join(filter(None, left))


def _stamp(text):
	"""The seconds since 1970 of a time as the container programs write it, or None."""
	found = re.match(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(\.\d+)?\s*(?:Z|([+-])(\d\d):?(\d\d))", text or "")
	if not found:
		return None
	stamp = calendar.timegm(tuple(int(found[i]) for i in range(1, 7))) + float(found[7] or 0)
	return stamp - (int(found[8] + "1") * (int(found[9]) * 3600 + int(found[10]) * 60) if found[8] else 0)


def _is_of(container, name):
	return container == name or container.startswith((name + "-", name + "_"))


def _containers(program, name):
	"""{id: (container, when it was made or last started, None when that is not told)} of the container NAME and those whose names start with
	it and - or _."""
	def ask(*words):
		return subprocess.run([program, *words], capture_output=True, text=True, errors="replace", timeout=30)
	listed = ask("ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}")
	listed.check_returncode()
	found = {words[0]: (words[1], None) for words in (line.split() for line in listed.stdout.splitlines()) if len(words) == 2 and _is_of(words[1], name)}
	if found:	# one that has gone meanwhile only fails the exit code
		for line in ask("inspect", "--type", "container", "--format", "{{json .Id}} {{json .Created}} {{json .State.StartedAt}}", *found).stdout.splitlines():
			words = [w.strip('"') for w in line.split('" "')]
			made = _stamp(words[1]) if len(words) == 3 else None
			if made is not None and words[0] in found:
				found[words[0]] = (found[words[0]][0], max(made, _stamp(words[2]) or 0))
	return found


def end_named(name, age, containers, grace=5, ended=0, live=(), seen=None, now=None, slack=0):
	"""End the work NAME that a job declared (`queue works`) AGE seconds ago in an attempt that ended ENDED seconds ago: "pgid:N", or a
	container and those whose names start with it and - or _. LIVE: [name, seconds since that attempt started] of what attempts which go on
	have declared here. The ages count from the time NOW of this machine; each may be up to SLACK too long, as the clocks of two machines are
	compared by a question and its answer. A container made after the end, or by one of those, stays; so does a group that one of them names,
	and all of which that cannot be told. SEEN: the processes of the group at an earlier look. What is left and why, "" when nothing is."""
	if name.startswith("pgid:"):
		return "" if any(row[0] == name for row in live) else _of_group(int(name[5:]), age + _since(now), grace, seen, slack)
	if not containers:
		return ""
	now = time.time() if now is None else now

	def left():
		"""The ids of the containers of that attempt; ValueError when one cannot be told from a later one."""
		ours = []
		for number, (container, made) in _containers(containers, name).items():
			if made is None:
				raise ValueError("no time of the container %s" % container)
			if made >= now - ended + slack or any(_is_of(container, other) and made >= now - since for other, since in live):
				continue
			if made >= now - ended:
				raise ValueError("whether the container %s was made after the end cannot be told" % container)
			ours.append(number)
		return ours
	try:
		ids = left()
		if ids:	# by id: a name may belong to a later container by now
			subprocess.run([containers, "rm", "-f", *ids], capture_output=True, timeout=60)
			ids = left()
		return "containers stay: %s" % ", ".join(ids) if ids else ""
	except (OSError, ValueError, subprocess.SubprocessError) as ex:
		return str(ex) or type(ex).__name__
