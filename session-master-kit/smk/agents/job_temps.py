"""The temporary folder of an agent job: JOB/tmp of its work folder, named to the agent and all it starts.

A path below JOB/tmp must leave room for a Unix socket. Where it does not, the folder is .smk/tmp/<8 hex digits> of the project. The
launcher notes a folder that it made itself in the job's record ("temp"); agent-done deletes no other one."""
import errno
import os
import re

from smk.base import platform_compat as PC
from smk.project import folders

_JAVA = "JAVA_TOOL_OPTIONS"


def place(work, project, job):
	"""The path of the temporary folder of JOB with the work folder WORK in the project folder PROJECT; nothing is made."""
	temp = os.path.join(work, folders.TEMP_FILES)
	limit = PC.socket_path_limit()
	if limit and len(os.fsencode(temp)) >= limit - folders.SOCKET_ROOM:
		temp = os.path.join(project, folders.TEMP, folders.TEMP_FILES, folders.short_job_name(job))
	return temp


def folder(work, project, job):
	"""Make and return the temporary folder of JOB. OSError when a link or a file is in its place."""
	temp = place(work, project, job)
	if os.path.dirname(temp) != work:
		folders.project_temp(project)
	os.makedirs(temp, exist_ok=True)
	if os.path.islink(temp) or os.path.isjunction(temp):
		raise NotADirectoryError(errno.ENOTDIR, "not a folder of its own", temp)
	return temp


def environment(work, project, job, env):
	"""The variables that send the temporary files of an agent, and of the programs it starts, to the folder of its job."""
	temp = folder(work, project, job)
	words = re.findall(r"""(?:"[^"]*"|'[^']*'|\S)+""", env.get(_JAVA, ""))	# quoted as the JVM reads them
	java = [w for w in words if not re.sub("[\"']", "", w).startswith("-Djava.io.tmpdir=")]
	java.append('"-Djava.io.tmpdir=%s"' % temp if " " in temp else "-Djava.io.tmpdir=%s" % temp)
	out = dict.fromkeys(("TMPDIR", "TMP", "TEMP", "SQLITE_TMPDIR", "GOTMPDIR", "CLAUDE_CODE_TMPDIR"), temp)
	out[_JAVA] = " ".join(java)
	return out
