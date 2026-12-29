"""Remembered solutions of merge conflicts (command `merge-memory`).

An entry is used only when the file path, the three sides of the conflict and the lines around it are exactly the same as before.
Entries are stored per project in <state folder>/merge-memory and are dropped when unused for DAYS days. `merge-patches --into DIR`
records the conflicts of DIR; `merge-memory learn DIR RESULT` stores how they were solved in RESULT."""
import contextlib
import difflib
import hashlib
import json
import os
import sys
import time

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.copies.merge import MARK_OURS, MARK_SEP, MARK_THEIRS, _lines, _with_eol

DAYS = 90	# an entry unused for this long is dropped
AROUND = 3	# lines before and after a conflict that must be the same
USAGE = "usage: master.py merge-memory list | show ID | forget ID | learn NEWDIR RESULT"
MARKS = tuple(m.rstrip() for m in (MARK_OURS, MARK_SEP, MARK_THEIRS))


def _state():
	from smk.session import home
	return home.STATE


def project_of(path):
	"""Return the project key of the folder PATH ("home" when it belongs to no registered project)."""
	from smk.session import home
	return (home.PROJECTS.owner(str(path)) if home.PROJECTS else None) or "home"	# a working copy: the project of its source


def folder(project, state=None):
	"""The store of PROJECT under the state folder STATE (default: the one of this session)."""
	return os.path.join(state or _state(), "merge-memory", project)


@contextlib.contextmanager
def _locked(project, state=None):
	"""One reader-and-writer of the store of PROJECT at a time."""
	top = folder(project, state)
	os.makedirs(top, exist_ok=True)
	with PC.state_files().locked(os.path.join(top, "store"), 30):
		yield


def _pack(lines):
	return [l.decode("latin-1") for l in lines]


def _unpack(lines):
	return [l.encode("latin-1") for l in lines]


def entry_key(path, base, ours, theirs, before, after):
	"""Return the key of one conflict: exact equality of the path, the three sides and the lines around it."""
	data = json.dumps([path, _pack(base), _pack(ours), _pack(theirs), _pack(before), _pack(after)])
	return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _load(path):
	try:
		with open(path, encoding="utf-8") as fh:
			return json.load(fh)
	except (OSError, ValueError):
		return None


def _write(path, data):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	PC.state_files().write_file(path, json.dumps(data))


def entries(project, state=None, prune=True):
	"""Return {key: entry} of PROJECT without those unused for DAYS days; PRUNE removes their files."""
	top, out, old = folder(project, state), {}, time.time() - DAYS * 86400
	try:
		names = sorted(os.listdir(top))
	except OSError:
		return out
	for name in names:
		if not name.endswith(".json"):
			continue
		path = os.path.join(top, name)
		entry = _load(path)
		if not isinstance(entry, dict):
			continue
		if entry.get("used", 0) < old:
			if prune:
				with contextlib.suppress(FileNotFoundError):	# another merge removed it
					os.remove(path)
		else:
			out[name[:-5]] = entry
	return out


def block_of(d, eol):
	"""Return the marker block of the conflict D (from merge3) as merge3 wrote it."""
	marks = [m[:-1] + eol for m in (MARK_OURS, MARK_SEP, MARK_THEIRS)]
	return [marks[0]] + _with_eol(d["ours"], eol) + [marks[1]] + _with_eol(d["theirs"], eol) + [marks[2]]


def around(merged, d, eol):
	"""Return (lines before, lines after) the conflict D in the lines MERGED."""
	start = d["marker"] - 1
	end = start + len(block_of(d, eol))
	return merged[max(0, start - AROUND):start], merged[end:end + AROUND]


def solve(project, path, merged, details, eol, record=True, state=None):
	"""Replace every conflict of MERGED that was solved before; return (lines, conflicts left, [(entry id, line)]).

	The keys are all taken from MERGED as merge3 wrote it. RECORD False reads only (a dry run)."""
	with _locked(project, state) if record else contextlib.nullcontext():
		return _solve(project, path, merged, details, eol, record, state)


def _solve(project, path, merged, details, eol, record, state):
	known = entries(project, state, prune=record)
	hits, left = [], []
	for d in details:
		key = entry_key(path, d["base"], d["ours"], d["theirs"], *around(merged, d, eol))
		entry = known.get(key)
		(hits if entry else left).append((d, key, entry))
	out, used, shift = list(merged), [], 0
	for d, key, entry in sorted(hits + left, key=lambda x: x[0]["marker"]):
		start = d["marker"] - 1 + shift
		if entry is None:
			d["marker"] = start + 1
			continue
		solution, block = _unpack(entry["solution"]), block_of(d, eol)
		out[start:start + len(block)] = solution
		shift += len(solution) - len(block)
		used.append((key[:12], start + 1))
		if record:
			_write(os.path.join(folder(project, state), key + ".json"), dict(entry, used=time.time()))
	return out, [x[0] for x in left], used


def _pending_folder():
	return os.path.join(_state(), "merge-memory-pending")	# beside the stores: a project key may be any word


def pending_path(newdir):
	name = hashlib.sha256(os.path.realpath(str(newdir)).encode("utf-8", "surrogateescape")).hexdigest()
	return os.path.join(_pending_folder(), name + ".json")


def pending_save(newdir, project, files):
	"""Record the conflicts written into NEWDIR. FILES: {path: (data as written, [conflict with base, ours, theirs, before, after, job])}."""
	for old in _old_pending():
		with contextlib.suppress(FileNotFoundError):
			os.remove(old)
	rows = {rel: {"data": data.decode("latin-1"), "conflicts": [
		dict({k: _pack(c[k]) for k in ("base", "ours", "theirs", "before", "after", "block")}, job=c["job"]) for c in conflicts]}
		for rel, (data, conflicts) in files.items()}
	_write(pending_path(newdir), {"project": project, "files": rows, "date": time.time()})


def _old_pending():
	top, old = _pending_folder(), time.time() - DAYS * 86400
	try:
		return [p for p in (os.path.join(top, n) for n in os.listdir(top)) if os.path.getmtime(p) < old]
	except OSError:
		return []


def pending_lines(target):
	"""Return the stripped lines of the conflicts recorded for the folder TARGET."""
	record = _load(pending_path(target)) or {}
	return {l.strip() for f in record.get("files", {}).values() for c in f["conflicts"] for side in ("ours", "theirs")
	        for l in _unpack(c[side])}


def _find(lines, block):
	found = [i for i in range(len(lines) - len(block) + 1) if lines[i:i + len(block)] == block]
	return found[0] if len(found) == 1 else None


def _solution(written, result, block):
	"""Return the lines which stand in RESULT in place of BLOCK of WRITTEN, or None when that is not certain."""
	i = _find(written, block)
	if i is None:
		return None
	j = i + len(block)
	pairs = {a + k: b + k for a, b, n in difflib.SequenceMatcher(None, written, result, autojunk=False).get_matching_blocks()
	         for k in range(n)}
	before, after = range(max(0, i - AROUND), i), range(j, min(len(written), j + AROUND))
	if any(k not in pairs for k in list(before) + list(after)):
		return None
	lo = pairs[i - 1] + 1 if i else 0
	hi = pairs[j] if j < len(written) else len(result)
	if lo > hi or any(pairs[k] != lo - (i - k) for k in before) or any(pairs[k] != hi + (k - j) for k in after):
		return None
	solution = result[lo:hi]
	if any(l.rstrip().startswith(MARKS[0:1] + MARKS[2:]) or l.rstrip() == MARKS[1] for l in solution):
		return None
	return solution


def learn(newdir, result):
	"""Store how the conflicts of NEWDIR were solved in RESULT; return (ids learned, [(path, reason not learned)])."""
	record = _load(pending_path(newdir))
	if not record:
		raise ValueError("no conflicts recorded for %s (made with merge-patches --into)" % newdir)
	learned, skipped = [], []
	for rel, info in record["files"].items():
		try:
			with open(os.path.join(result, *rel.split("/")), "rb") as fh:
				solved = _lines(fh.read())
		except OSError:
			skipped.append((rel, "not in the result"))
			continue
		written = _lines(info["data"].encode("latin-1"))
		for c in info["conflicts"]:
			sides = {k: _unpack(c[k]) for k in ("base", "ours", "theirs", "before", "after", "block")}
			solution = _solution(written, solved, sides.pop("block"))
			if solution is None:
				skipped.append((rel, "solution not clear (still marked, or the lines around it were changed too)"))
				continue
			key = entry_key(rel, **sides)
			with _locked(record["project"]):
				_write(os.path.join(folder(record["project"]), key + ".json"), dict(
					{k: _pack(v) for k, v in sides.items()}, path=rel, solution=_pack(solution), job=c["job"],
					date=time.strftime("%Y-%m-%d"), used=time.time()))
			learned.append(key[:12])
	return learned, skipped


def _matching(project, ident):
	"""(key, entry) of the one solution whose id begins with IDENT."""
	found = [(k, e) for k, e in entries(project, prune=False).items() if k.startswith(ident)]
	if len(found) != 1 or not ident:
		raise ValueError("%s entries match %r" % (len(found) or "no", ident))
	return found[0]


def cli(_name, args):
	"""Entry of `master.py merge-memory`."""
	from smk.session import home
	project = (home.asked_project() or "home")
	try:
		if args == ["list"]:
			with _locked(project):	# old solutions are removed: not one that a merge writes again just now
				rows = entries(project)
			for key, e in sorted(rows.items(), key=lambda x: (x[1]["date"], x[0])):
				print("%s  %s  %s  %s" % (key[:12], e["date"], e["job"], e["path"]))
			print("%d remembered solution(s) of project %s" % (len(rows), project))
		elif len(args) == 2 and args[0] in ("show", "forget"):
			if args[0] == "forget":
				with _locked(project):
					key, _ = _matching(project, args[1])
					os.remove(os.path.join(folder(project), key + ".json"))
				print("forgotten: %s" % key[:12])
				return
			key, e = _matching(project, args[1])
			print("%s  %s  %s  %s" % (key[:12], e["date"], e["job"], e["path"]))
			for name in ("before", "base", "ours", "theirs", "after", "solution"):
				print("--- %s" % name)
				sys.stdout.write("".join(_unpack(e[name])[i].decode("utf-8", "replace") for i in range(len(e[name]))))
		elif len(args) == 3 and args[0] == "learn":
			learned, skipped = learn(args[1], args[2])
			for rel, why in skipped:
				print("not learned: %s: %s" % (rel, why))
			print("learned %d solution(s)%s" % (len(learned), ": " + " ".join(learned) if learned else ""))
		else:
			raise KitError(USAGE, code=2)
	except (OSError, ValueError) as ex:
		raise KitError("merge-memory: %s" % ex) from ex
