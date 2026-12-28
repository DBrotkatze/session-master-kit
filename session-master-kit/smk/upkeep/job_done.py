"""What the kit deletes of a closed job, at agent-done and by `outside --apply`: its temporary folder and its copy, each only when it is
certainly the job's own, holds nothing new and no process uses it. In every doubt it stays, and the line says why."""
import hashlib
import os
import re
import shutil
import stat

from smk.agents import job_temps, registry, workdirs
from smk.base.flat import submod
from smk.project import folders
from smk.session import home, identity, locking, master_lock, running

_RESULT = re.compile(r"\.(patch|diff|md)$|^report", re.I)	# in a temporary folder: a patch or a report


def _ended(job):
	"""The record of JOB when it is the only one, is marked done and none of its processes may still run, else None."""
	rows = [e for e in running.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
	entry = rows[0] if len(rows) == 1 else {}
	if not entry.get("done") or registry.agent_state(entry) == "RUNNING":
		return None
	alive = any(entry.get(who + "_pid") and identity.identity_state(entry[who + "_pid"], entry.get(who + "_lstart")) != "dead"
	            for who in ("launcher", "worker"))
	return None if alive else entry


def _link(path):
	return os.path.islink(path) or os.path.isjunction(path)


def _below(path, top):
	return os.path.realpath(path).startswith(os.path.realpath(top).rstrip(os.sep) + os.sep)


def _entries(top):
	"""(relative path with "/", path) of everything below TOP that is no real folder; OSError when a folder cannot be read."""
	def failed(ex):
		raise ex

	for dp, dirs, files in os.walk(top, onerror=failed):
		linked = [d for d in dirs if _link(os.path.join(dp, d))]
		dirs[:] = [d for d in dirs if d not in linked]
		for name in linked + files:
			path = os.path.join(dp, name)
			yield os.path.relpath(path, top).replace(os.sep, "/"), path


def _temp_holds(temp, old=None):
	"""What in the temporary folder TEMP speaks against its removal, or None. OLD: the name it had, which a link inside may still use."""
	for rel, path in _entries(temp):
		if _link(path):
			if not (_below(path, temp) or old and _below(path, old)):
				return "a link that leads outside: %s" % rel
		elif _RESULT.search(os.path.basename(path)):
			return "a patch or report: %s" % rel
	return None


def _own(entry, temp):
	"""True when TEMP is the place that the kit gives the job of ENTRY, and no link leads there."""
	work, key = entry.get("work_dir") or "", entry.get("project_id") or "home"
	try:
		project = str(home.PROJECTS.folder(key) if home.PROJECTS else home.REPO)
	except (KeyError, ValueError):
		return False
	if not work or temp != job_temps.place(work, project, entry["agent"]) or not os.path.isdir(temp) or _link(temp):
		return False
	base = work if os.path.dirname(temp) == work else project
	return os.path.realpath(temp) == os.path.join(os.path.realpath(base), os.path.relpath(temp, base))


def _delete(job, entry, path, still, holds):
	"""Delete the folder PATH of the closed job. It is renamed under the registry's lock, so that a run that starts meanwhile keeps its own.
	STILL is asked again under that lock, and HOLDS once more of the renamed folder: what was added or changed meanwhile keeps the folder,
	which gets its name back. Return None when it is gone, else why not."""
	tomb = os.path.join(os.path.dirname(path), "%s%d-%s-%s" % (workdirs.REMOVING, os.getpid(), os.urandom(4).hex(), folders.TEMP_FILES))
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		if _ended(job) != entry or not still():
			return "the job changed"
		os.rename(path, tomb)
	try:
		why = holds(tomb)
	except Exception as ex:	# whatever cannot be told keeps the folder
		why = str(ex)
	if why:
		with open(master_lock.GUARD, "a+") as guard:
			locking.lock_ex(guard)
			if os.path.lexists(path):
				return "%s; what was there is in %s" % (why, tomb)
			os.rename(tomb, path)
		return why
	try:
		submod("maintenance_files")._remove(tomb)
	except OSError as ex:
		return "not deleted completely, the rest is in %s: %s" % (tomb, ex)
	return None


def _temp(job, entry, temp, apply):
	"""The line about the temporary folder TEMP of ENTRY; APPLY deletes it when nothing speaks against that."""
	maintenance_files = submod("maintenance_files")
	if not _own(entry, temp):
		return "temporary folder kept (not certain that it is this job's own): %s" % temp
	try:
		why = _temp_holds(temp)
		if not why:
			maintenance_files._Guard().check(temp)
			if not apply:
				return "temporary folder would be removed: %s" % temp
			why = _delete(job, entry, temp, lambda: _own(entry, temp), lambda tomb: _temp_holds(tomb, temp))
	except (maintenance_files._Keep, OSError) as ex:
		why = str(ex)
	return "temporary folder kept (%s): %s" % (why, temp) if why else "temporary folder removed: %s" % temp


def _copy_holds(copies, job, path, files):
	"""What in the copy PATH of JOB is not as it was when the copy was made (FILES of its manifest), or None. Every file is read."""
	if os.path.lexists(copies._next_base_path(job)):
		return "a refresh of it is not finished"
	seen = set()
	for rel, file in _entries(path):
		if _link(file):
			return "a link: %s -> %s" % (rel, os.path.realpath(file))
		if rel not in files:
			return "an added file: %s" % rel
		mode = os.lstat(file).st_mode
		if not stat.S_ISREG(mode):
			return "not a file: %s" % rel
		with open(file, "rb") as f:
			sha = hashlib.file_digest(f, "sha256").hexdigest()
		if sha != files[rel][0] or copies._mode(os.lstat(file)) != files[rel][3]:
			return "a changed file: %s" % rel
		seen.add(rel)
	missing = sorted(set(files) - seen)
	return "a deleted file: %s" % missing[0] if missing else None


def _copy_of(copies, job):
	"""The folder of the copy that the registry holds for JOB, or None."""
	path = (copies.read_registry().get(job) or {}).get("path")
	return path if path and os.path.isdir(path) else None


def _copy(job, entry, path, apply):
	"""The line about the copy PATH of the job of ENTRY; APPLY deletes it when nothing speaks against that."""
	copies, maintenance_files = submod("copies"), submod("maintenance_files")
	name = entry["agent"]
	try:
		if _link(path):
			return "copy kept (it is a link): %s" % path
		with copies._copy_lock(name):
			files = copies.copy_info(name)["manifest"]["files"]
			why = _copy_holds(copies, name, path, files) or "; ".join(workdirs.keep_match(name, workdirs.keep_jobs([name], strict=True)))
			if not why:
				maintenance_files._Guard().check(path)
				if not apply:
					return "copy would be removed: %s" % path
				why = _delete(job, entry, path, lambda: _copy_of(copies, name) == path, lambda tomb: _copy_holds(copies, name, tomb, files))
			if not why:
				for base in copies.base_files(name):
					try:
						os.remove(base)
					except OSError:
						pass
				copies.update_registry(name, {"swept": copies._now()})
	except Exception as ex:	# whatever cannot be told keeps the copy
		why = str(ex)
	return "copy kept (%s): %s" % (why, path) if why else "copy removed: %s" % path


def finish(job):
	"""After agent-done of JOB: delete its temporary folder and its copy below its work folder. A job that is not closed (a handoff, a new
	run) keeps both. A work folder of before (tooling.old_agent_dirs, the state folder) is left to `outside`."""
	entry = _ended(job)
	if not entry:
		return []
	lines, temp, work = [], entry.get("temp"), entry.get("work_dir")
	if temp and os.path.lexists(temp):
		lines.append(_temp(job, entry, temp, True))
	path = _copy_of(submod("copies"), entry["agent"])
	if path and work and _below(path, work):
		if workdirs._root_of(work):
			lines.append(_copy(job, entry, path, True))
		else:
			lines.append("copy kept (a work folder from before; see `outside`): %s" % path)
	for line in lines:
		print(line)
	return lines


def old_folder(path, kind, apply):
	"""The lines about the folder PATH of kind KIND which `outside` lists; APPLY deletes what is certainly a closed job's and holds nothing
	new. The other files of a work folder stay, and with them the folder."""
	copies = submod("copies")
	path = os.path.realpath(path)
	if kind == "copy":
		job = next((j for j, info in copies.read_registry().items()
		            if isinstance(info, dict) and info.get("path") and os.path.realpath(info["path"]) == path), None)
		entry = job and _ended(job)
		if not entry:
			return ["kept (no record of a closed job that made it)"]
		return [_copy(job, entry, _copy_of(copies, entry["agent"]), apply)]
	job = os.path.basename(path)
	entry = _ended(job) if kind == "old work folder" else None
	if not entry or os.path.realpath(entry.get("work_dir") or os.sep) != path:
		return ["kept (no record of a closed job that started in it)"]
	lines, temp, copy = [], entry.get("temp"), _copy_of(copies, entry["agent"])
	if temp and os.path.lexists(temp) and _below(temp, path):
		lines.append(_temp(job, entry, temp, apply))
	if copy and _below(copy, path):
		lines.append(_copy(job, entry, copy, apply))
	if apply:
		try:
			os.rmdir(path)	# only an empty folder can go this way
			lines.append("empty work folder removed")
		except OSError:
			lines.append("the other files stay")
	else:
		lines.append("the other files would stay")
	return lines
