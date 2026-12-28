"""What agent-done deletes of a finished job: the temporary folder that the launcher made for it, nothing else."""
import os
import shutil

from smk.agents import job_temps, registry, workdirs
from smk.base.flat import submod
from smk.project import folders
from smk.session import home, identity, locking, master_lock, running


def _ended(job):
	"""The record of JOB when it is the only one, is marked done and none of its processes may still run, else None."""
	rows = [e for e in running.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
	entry = rows[0] if len(rows) == 1 else {}
	if not entry.get("done") or registry.agent_state(entry) == "RUNNING":
		return None
	alive = any(entry.get(who + "_pid") and identity.identity_state(entry[who + "_pid"], entry.get(who + "_lstart")) != "dead"
	            for who in ("launcher", "worker"))
	return None if alive else entry


def _own(entry, temp):
	"""True when TEMP is the place that the kit gives the job of ENTRY, and no link leads there."""
	work, key = entry.get("work_dir") or "", entry.get("project_id") or "home"
	try:
		project = str(home.PROJECTS.folder(key) if home.PROJECTS else home.REPO)
	except (KeyError, ValueError):
		return False
	if not work or temp != job_temps.place(work, project, entry["agent"]) or not os.path.isdir(temp):
		return False
	base = work if os.path.dirname(temp) == work else project
	return os.path.realpath(temp) == os.path.join(os.path.realpath(base), os.path.relpath(temp, base))


def _remove(job, entry, temp):
	"""Delete the folder TEMP of ENTRY. It is renamed under the registry's lock, so that a run that starts meanwhile keeps its own."""
	maintenance_files = submod("maintenance_files")
	if not _own(entry, temp):
		return "temporary folder kept (not certain that it is this job's own): %s" % temp
	try:
		maintenance_files._Guard().check(temp)
	except maintenance_files._Keep as ex:
		return "temporary folder kept (%s): %s" % (ex, temp)
	tomb = os.path.join(os.path.dirname(temp), "%s%d-%s-%s" % (workdirs.REMOVING, os.getpid(), os.urandom(4).hex(), folders.TEMP_FILES))
	try:
		with open(master_lock.GUARD, "a+") as guard:
			locking.lock_ex(guard)
			if _ended(job) != entry or not _own(entry, temp):
				return "temporary folder kept (the job changed): %s" % temp
			os.rename(temp, tomb)
	except OSError as ex:
		return "temporary folder kept (%s): %s" % (ex, temp)
	shutil.rmtree(tomb, ignore_errors=True)
	return ("temporary folder removed: %s" % temp) if not os.path.lexists(tomb) else "temporary folder could not be removed: %s" % tomb


def finish(job):
	"""After agent-done of JOB: delete its temporary folder. A folder that the launcher did not make, that a process uses, or of a job that is
	not closed (a handoff, a new run) stays. Copies, reports, patches and pictures always stay; a copy is named."""
	entry = _ended(job)
	if not entry:
		return []
	lines, temp = [], entry.get("temp")
	if temp and os.path.lexists(temp):
		lines.append(_remove(job, entry, temp))
	path = (submod("copies").read_registry().get(entry["agent"]) or {}).get("path")
	if path and entry.get("work_dir") and os.path.isdir(path) and os.path.realpath(path).startswith(os.path.realpath(entry["work_dir"]) + os.sep):
		lines.append("copy stays: %s" % path)
	for line in lines:
		print(line)
	return lines
