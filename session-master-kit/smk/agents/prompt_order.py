"""Fixed parts of a prompt first: standing text, then what changes with the job, so that a provider reads the start from its cache.

`check` judges a brief or an Agent prompt before the start. It refuses only clear cases and says nothing about text without a rules
line. `changed` and `first_request` keep, per project, kind, provider and model, the hashes of the fixed part a launcher built and the
cached tokens of the first requests (state file prompt-fixed.json; a lost sample is harmless, so there is no lock).
"""
import hashlib
import json
import os
import re
import statistics

# the line that starts the standing text
_RULES = re.compile(r"(?i)Hard rules read\b|\bRead first\b|\bRead\b[^\n]*\brules\b[^\n]*?\bfirst\b|master\.py[\"']? rules ")
# the line that starts the task: a heading or field at the start of a line
_TASK = re.compile(r"^\s*(?:#{1,6}\s*)?(?:\d+[.)]\s*)?(?:USER'S WORDS\b|(?:Goal|GOAL|Task|TASK|Job|JOB)\b[^:\n]{0,40}:|(?:GOAL|TASK)[ \t]*$)")
_REPORT = re.compile(r"(?i)^\W*(?:\d+[.)]\s*)?(?:report form|report:|status file:)")
# the lines the kit writes to name the project or repository: their paths may hold any name
_KIT_LINE = re.compile(r"Project \S+\. Work in |Read .+ before starting\.$|Docs: .+\. Tools: |[^:]* repo (?:[/~]|[A-Za-z]:[\\/]).*\.$")
_VOLATILE = (
	("a date", re.compile(r"\b20\d\d-\d\d-\d\d\b|\b20\d{6}\b|\b\d{1,2} (?:January|February|March|April|May|June|July|August|September|October|November|December)\b")),
	("a time", re.compile(r"(?<![\d.:])(?:[01]?\d|2[0-3]):[0-5]\d(?![\d.:])")),
	("a task number", re.compile(r"(?<![\w-])T\d+\b")),
	# a source file in a folder called agents is no work folder; a folder with such an ending is one
	("a work folder", re.compile(r"[\\/]agents[\\/](?![\w.-]*\.(?:py|sh|md|js|json|toml|txt|ps1)(?![\w\\/-]|\.[\w-]|#[^\s\\/]*[\\/]))[\w.-]+")),
)
ORDER = ("Order: 1. the rules line (\"Read ... first\"), 2. standing instructions and the form of status file and report, "
         "3. then job name, task number, date, work folder and the task.")


def check(text, job=""):
	"""-> (refusal, hint) for a brief or an Agent prompt TEXT of the job JOB; "" where there is nothing to say."""
	lines = str(text or "").splitlines()
	first = lambda pattern: next((i for i, line in enumerate(lines) if pattern.search(line)), None)
	rules = first(_RULES)
	if rules is None:
		return "", ""
	task = first(_TASK)
	found = list(_VOLATILE)
	if len(job) >= 5 and re.search(r"[-\d]", job):	# a job called like a plain word is not looked for
		found.append(("the job name", re.compile(r"(?<![\w-])%s(?![\w-])" % re.escape(job))))
	why = title = ""
	if task is not None and task < rules:
		why = "the rules line (line %d) comes after the task (line %d)" % (rules + 1, task + 1)
	else:
		for number, line in enumerate(lines[:rules], 1):
			what = next((name for name, pattern in found if pattern.search(line)), "")
			if line.lstrip().startswith("MODEL:") or _KIT_LINE.match(line):	# the launch setting's reason may name a date
				continue
			if what and number == 1 and line.startswith("#"):	# a title: said, not refused
				title = "Prompt order: the title (line 1) has %s. %s" % (what, ORDER)
			elif what:
				why = "%s stands before the rules line (line %d)" % (what, number)
				break
	if why:
		return "Blocked (rule: fixed parts of a prompt first): %s. %s" % (why, ORDER), ""
	if title:
		return "", title
	report = first(_REPORT)
	if task is not None and report is not None and report > task:
		return "", "Prompt order: the status or report form (line %d) comes after the task. %s" % (report + 1, ORDER)
	return "", ""


def _load(state):
	try:
		with open(os.path.join(state, "prompt-fixed.json"), encoding="utf-8") as f:
			data = json.load(f)
		return data if isinstance(data, dict) else {}
	except (OSError, ValueError):
		return {}


def _save(state, data, write):
	try:
		write(os.path.join(state, "prompt-fixed.json"), json.dumps(data, indent="\t").encode("utf-8"))
	except OSError:
		pass


def _row(data, key):
	row = data.get(key)
	if not isinstance(row, dict):
		row = data[key] = {}
	return row


def changed(state, key, text, write):
	"""Record the fixed part TEXT of KEY; -> one line naming the files that changed it since the last start, else ""."""
	digest = lambda s: hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:16]
	parts = re.split(r"(?m)^Contents of (.+):$", text)
	files = {"(preamble)": digest(parts[0])}
	files.update((name, digest(body)) for name, body in zip(parts[1::2], parts[2::2]))
	data = _load(state)
	row = _row(data, key)
	old = row.get("files")
	if row.get("hash") == digest(text):
		return ""
	row.update(hash=digest(text), files=files, reads=[])	# a new fixed part has no usual cache read yet
	_save(state, data, write)
	if not isinstance(old, dict):
		return ""
	names = [n for n in dict.fromkeys([*files, *old]) if files.get(n) != old.get(n)] or ["(order of the files)"]
	return "the fixed part of the prompt (%s) changed since the last start: %s" % (key, ", ".join(names))


def first_request(state, key, written, read, write):
	"""Note the cache tokens of a first request; -> one warning line when READ is under half of the usual one for KEY, else ""."""
	data = _load(state)
	row = _row(data, key)
	reads = row.get("reads")
	reads = [n for n in reads if isinstance(n, int) and 0 <= n < 10 ** 12] if isinstance(reads, list) else []
	usual = statistics.median(reads) if len(reads) >= 3 else 0
	row["reads"] = (reads + [read])[-20:]
	_save(state, data, write)
	if read < usual / 2:
		return "the first request read %d tokens from the cache, usual for %s: %d (written: %d)" % (read, key, usual, written)
	return ""
