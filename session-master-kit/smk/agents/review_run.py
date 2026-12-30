"""What the kit does around a review agent: its fault file, the reminder to keep it, and the verdict at its end. A review whose
context overran never counts as a pass; a joint one is queued again in two parts."""
import json
import os
from pathlib import Path
import re
import time

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import settings
from smk.session import home

FAULTS = "faults.md"
FAULTS_HEADER = ("# Faults, one line each, written as found: file:line | what goes wrong and when | grade (critical, major or minor) | proven or only read\n"
                 "# For a joint review use the format in the review order.\n"
                 "# Nothing yet: `no fault so far (what was read)`. A fault that proved wrong is struck with the reason.\n")
BRIEF_LINE = ("REVIEW FAULTS: append every fault to faults.md in your work folder as soon as you find it, before you read on: file:line, "
              "what goes wrong and when, grade (critical, major or minor), proven or only read. For a joint review use the order's line format. "
              "Never collect faults in your context for the end. After a "
              "compaction or a restart read faults.md first. Make the report from it; strike a fault that proved wrong, with the reason. "
              "Nothing found yet: add a line `no fault so far` with what you have read.")
FAULTS_ENV, LIMIT_ENV = "SMK_REVIEW_FAULTS", "SMK_REVIEW_LIMIT"
QUIET_SECONDS = 600	# the longest a review runs without a new line before it is reminded
RESULTS = "review-results.json"
SIZES = re.compile(r"(?m)^CHANGE SIZES: (\{.*\})[ \t]*\r?$")
MARKER = re.compile(r"(?m)^JOINT REVIEW: batch (\S+); changes: (.+?)[ \t]*\r?$")
ORDER_PATH = re.compile(r"""[^\s"'`()|]*batch-[^\s"'`()|/\\]+[/\\]review(?:-[\w-]+)?\.md""")
FINDING = re.compile(r"(?m)^(?:[^|\n#]+\|){3}[^\n]*$")
SINGLE = re.compile(r"(?m)^[ \t]*SINGLE REVIEW:[ \t]*(?![<\s])[^\n]*[^\W\d_]{3}")
PRE_RELEASE = re.compile(r"(?m)^[ \t]*PRE-RELEASE REVIEW:[ \t]*\d+\.\d+\.\d+(?!\w|\.\d)")
PLACE = re.compile(r"\b[\w./-]+\.[A-Za-z]{1,5}:\d+\b")


def with_line(text):
	"""TEXT (a brief) with the fixed line about the fault file; unchanged when it holds it."""
	return text if BRIEF_LINE in text else text.rstrip("\n") + "\n\n" + BRIEF_LINE + "\n"


def prepare(work, follow_up):
	"""Create faults.md of a review in the work folder WORK and return its path; an earlier run's file is kept beside it."""
	path = Path(work) / FAULTS
	if path.is_file() and not follow_up and entries(path):
		path.replace(path.with_name("faults-%s.md" % os.urandom(6).hex()))
	if follow_up and path.is_file():
		return path
	Path(work).mkdir(parents=True, exist_ok=True)
	path.write_text(FAULTS_HEADER, encoding="utf-8")
	(Path(work) / "faults.state").unlink(missing_ok=True)
	return path


def entries(path):
	"""The lines of the fault file PATH that the reviewer wrote."""
	try:
		text = Path(path).read_text(encoding="utf-8", errors="replace")
	except OSError:
		return []
	return [line for line in text.splitlines() if line.strip() and not line.startswith("#")]


def reminder(faults, context, limit, now=None):
	"""Return the reminder a running review gets, or None: 10 minutes, or the step over half of its context LIMIT, without a new line
	in FAULTS. The last seen state lies beside the file."""
	faults, now = Path(faults), time.time() if now is None else now
	state = faults.with_name("faults.state")
	count = len(entries(faults))
	due = None

	def change(seen):
		nonlocal due
		fresh = {"count": count, "time": now, "context": context}
		if not seen or count > seen["count"]:
			return fresh
		if now - seen["time"] >= QUIET_SECONDS:
			due = "%d minutes" % ((now - seen["time"]) // 60)
		elif limit and seen["context"] < limit / 2 <= context:
			due = "half of your context"
		return fresh if due else seen
	PC.state_files().update_json(str(state), change)
	return ("REVIEW: no new line in %s since %s. Write every fault you know of now, one line each, before you read on; none yet: "
	        "add `no fault so far` with what you have read." % (faults, due)) if due else None


def compaction_text():
	"""The first text a review gets after a compaction, or None outside a review."""
	path = os.environ.get(FAULTS_ENV)
	return ("Your context was compacted. Read %s first: it holds the faults you have found. A compacted review does not count as a "
	        "pass; still finish the report." % path) if path else None


def _findings(text):
	"""The finding lines `JOB | kind | PLACE | what` of the report TEXT."""
	return [line for line in FINDING.findall(text) if not set(line) <= set("|-: ") and not line.lstrip().startswith("|")]


def reports_faults(text):
	"""True when the report TEXT names faults: `GATE: FAIL`, a finding line `JOB | kind | PLACE | what`, or a file:line."""
	return bool(re.search(r"\bGATE: FAIL\b", text) or PLACE.search(text) or _findings(text))


def verdict(overrun, report, faults):
	"""Return (verdict, why) of an ended review: "overrun", "unknown", "faults.md missing" or "ok". OVERRUN: (state, why) of the
	provider; REPORT: the report text; FAULTS: the fault file."""
	state, why = overrun
	if state in ("compacted", "limit"):
		return "overrun", why
	said = entries(faults)
	if re.search(r"\bGATE: FAIL\b", report) or _findings(report):	# a failed review: the placeholder of an empty file is no fault
		said = [line for line in said if not line.lstrip(" -*`>\t").lower().startswith("no fault")]
	if reports_faults(report) and not said:
		return "faults.md missing", "the report names faults and faults.md holds none"
	if state != "clean":
		return "unknown", why
	if not report.strip():
		return "unknown", "it left no report"
	return "ok", ""


# ---- joint reviews ----

def joint(brief):
	"""Return (batch number, [changes], order file or None) of the joint review the BRIEF is for, else None."""
	found = MARKER.search(brief)
	if found and found[2].split():
		return found[1], found[2].split(), None
	for path in ORDER_PATH.findall(brief):
		try:
			found = MARKER.search(Path(os.path.expanduser(path)).read_text(encoding="utf-8"))
		except (OSError, UnicodeDecodeError):
			continue
		if found and found[2].split():
			return found[1], found[2].split(), path
	return None


def halves(changes, weights, related):
	"""Split CHANGES into two parts of about equal WEIGHTS {change: size}. RELATED {change: keys}: changes that share a key (a file,
	a task) stay together, unless that leaves only one part."""
	groups = []	# (keys, changes)
	for name in changes:
		keys, members = set(related.get(name, ())), [name]
		for group in [g for g in groups if g[0] & keys]:
			keys |= group[0]
			members = group[1] + members
			groups.remove(group)
		groups.append((keys, members))
	units = [members for _, members in groups]
	if len(units) < 2:
		units = [[name] for name in changes]
	parts = [[], []]
	for unit in sorted(units, key=lambda u: -sum(weights.get(n, 1) for n in u)):
		min(parts, key=lambda p: (sum(weights.get(n, 1) for n in p), len(p))).extend(unit)
	return [sorted(part, key=changes.index) for part in parts if part]


def single_refusal(key, brief):
	"""Why a review with the BRIEF may not start in project KEY: with joint reviews on, one outside the batch list needs a reason."""
	if home.PROJECTS and key != "home":	# as upkeep.batch.setting, which is above this layer
		on = settings.own("batch.review", key, home.PROJECTS.rows[key])
	else:
		on = settings.checked("batch.review", (home.CONFIG.get("batch") or {}).get("review"))
	if not on or joint(brief) or SINGLE.search(brief) or PRE_RELEASE.search(brief):
		return ""
	return ("batch.review: changes are reviewed together. Put the change on the list (`master.py batch add JOB`) and review it with "
	        "`master.py batch review N`; a review of one change outside the list needs the brief line `SINGLE REVIEW: <reason>`, one "
	        "before a release `PRE-RELEASE REVIEW: X.Y.Z`")


def part_text(text, changes, keep):
	"""The order or brief TEXT of a joint review of CHANGES, cut down to the changes KEEP."""
	for name in changes:
		if name not in keep:
			text = re.sub(r"(?m)^\| %s \|[^\n]*\n?" % re.escape(name), "", text)
			text = re.sub(r"[ \t]?(?<![\w.-])%s=PLANTED/CAUGHT" % re.escape(name), "", text)
	return MARKER.sub(lambda m: "JOINT REVIEW: batch %s; changes: %s" % (m[1], " ".join(keep)), text)


def part_brief(brief, order, job, name, changes, keep, folder):
	"""Write the brief of the part KEEP under FOLDER for the job NAME, made from the first BRIEF of JOB; return its path."""
	os.makedirs(folder, exist_ok=True)
	text = re.sub(r"(?<![\w-])%s(?![\w-])" % re.escape(job), lambda _: name, brief)
	if order:
		source = Path(os.path.expanduser(order))
		own = source.with_name("review-%s.md" % name)
		own.write_text(part_text(source.read_text(encoding="utf-8"), changes, keep), encoding="utf-8")
		text = text.replace(order, str(own))
	text = part_text(text, changes, keep)
	text = text.rstrip("\n") + "\n\nThis review is one part of a repeated joint review. Review only these changes: %s.\n" % " ".join(keep)
	path = os.path.join(folder, name + ".md")
	Path(path).write_text(text, encoding="utf-8")
	return path


def sizes(brief, order, changes):
	"""Return ({change: bytes of its diff}, {change: files and tasks}) from the sizes line of the BRIEF or its ORDER file; a change
	without one weighs 1."""
	texts = [brief]
	if order:
		try:
			texts.append(Path(os.path.expanduser(order)).read_text(encoding="utf-8"))
		except (OSError, UnicodeDecodeError):
			pass
	weights, related = {}, {}
	for found in (SIZES.search(t) for t in texts):
		if not found:
			continue
		try:
			rows = json.loads(found[1])
			for name in changes:
				if name in rows:
					weights[name], related[name] = rows[name][0] or 1, set(rows[name][1])
		except (ValueError, TypeError, IndexError, KeyError):
			continue
		break
	return weights, related


# ---- records ----

def results_path():
	"""The file of the review results."""
	return os.path.join(home.STATE, RESULTS)


def results():
	"""The review results, oldest first."""
	rows = PC.state_files().read_json(results_path(), default={}, kind=dict).get("runs")
	return rows if isinstance(rows, list) else []


def record(row):
	"""Add ROW to the results; return False when a repeat of the same batch and changes is recorded already."""
	fresh = [True]

	def change(doc):
		rows = doc.setdefault("runs", [])
		if row.get("repeat") and any(r.get("repeat") and r.get("batch") == row.get("batch") and r.get("changes") == row.get("changes") for r in rows):
			fresh[0] = False
			row["repeat"] = row["refused"] = []
		rows.append(row)
		return doc
	os.makedirs(home.STATE, exist_ok=True)
	PC.state_files().update_json(results_path(), change)
	return fresh[0]


def refusal(number, jobs):
	"""Why the review of batch NUMBER may not be recorded as done for the changes JOBS, or "": the latest review of each counts."""
	latest = {}
	for row in results():
		if row.get("batch") == number:
			latest.update((job, row) for job in row.get("changes") or ())
	bad = ["%s: %s (%s), job %s" % (job, latest[job]["verdict"], latest[job]["why"], latest[job]["job"])
	       for job in jobs if job in latest and latest[job]["verdict"] != "ok"]
	return "; ".join(bad)


def unproven(number, jobs):
	"""The changes of JOBS for which batch NUMBER has no verdict that counts from a review job other than the coders of JOBS; the latest one of each counts, a GATE: FAIL never."""
	latest = {}
	for row in results():
		if row.get("batch") == number:
			latest.update((job, row) for job in row.get("changes") or ())
	return [job for job in jobs if job not in latest or latest[job]["verdict"] != "ok" or latest[job].get("gate") == "FAIL" or latest[job]["job"] in jobs]


def void(paths, why):
	"""Take the pass out of the reports PATHS of a review that does not count."""
	for path in paths:
		try:
			text = Path(path).read_text(encoding="utf-8", errors="replace")
		except OSError:
			continue
		head = "GATE: VOID (%s)\n" % why
		if not text.startswith("GATE: VOID"):
			Path(path).write_text(head + re.sub(r"\bGATE: PASS\b", "GATE: NOT COUNTED", text), encoding="utf-8")


def settle(*, job, run, brief, work, tasks, provider, model, overrun, status_path, queue):
	"""Judge the ended review run of JOB: record it, void a pass that does not count, and for an overrun joint review queue the two
	parts with QUEUE(name, brief path) -> "" or why not. Return the message for the master, "" for a review that counts."""
	work = Path(work)
	reports = [p for p in (work / "report.md", work / "final.md") if p.is_file()]
	report = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in reports)
	name, why = verdict(overrun, report, work / FAULTS)
	found = joint(brief)
	row = {"job": job, "run_id": run, "verdict": name, "why": why, "time": int(time.time())}
	if found:
		row.update(batch=found[0], changes=found[1])
	if name == "ok":
		if re.search(r"\bGATE: FAIL\b", report):	# a valid review which passes nothing
			row["gate"] = "FAIL"
		record(row)
		return ""
	void(reports + ([Path(status_path)] if status_path and os.path.isfile(status_path) else []), name + ": " + why)
	kept = [str(p) for p in reports + [work / FAULTS] if p.is_file()]
	message = "review %s does not count: %s (%s). Findings: %s." % (job, name, why, " ".join(kept))
	if name != "overrun" or not found:
		record(row)
		if name == "overrun":
			message += " It reviews one change or names no joint review, so it is not repeated: decide how to go on."
		return message
	number, changes, order = found
	weights, related = sizes(brief, order, changes)
	if len(changes) < 2:
		record(row)
		return message + " One change alone overran (%s, %s): it goes to you." % (changes[0], _kb(weights.get(changes[0])))
	if not _repeat_on():
		record(row)
		return message + " The automatic repeat is off (reviews.repeat_on_overrun)."
	parts = halves(changes, weights, related)
	names = ["%s-%s" % (job, "ab"[i]) for i in range(len(parts))]
	row.update(repeat=names, refused=list(names))	# a part leaves this list once the queue has it: whatever stops this, the next settlement goes on
	os.makedirs(home.STATE, exist_ok=True)
	folder = os.path.join(home.STATE, "review-briefs")
	os.makedirs(folder, exist_ok=True)
	with open(os.path.join(folder, "batch-%s.lock" % re.sub(r"\W", "_", str(number))), "a+") as guard:	# one lock per batch: another batch never waits
		if not PC.lock_ex(guard, 5):
			record(row)
			return message + " Another settlement queues its repeat."
		names, left = (names, names) if record(row) else _pending(found)	# recorded before, perhaps by another review job: its parts go on
		if not left:
			return message + " Its repeat was queued before."
		for part, new in zip(parts, names):
			if new not in left:
				continue
			path = part_brief(brief, order, job, new, changes, part, folder)
			problem = queue(new, path)
			if not problem or problem.endswith("is in the queue already"):
				problem = ""
				_queued(found, names, new)
			message += " Part %s (%s): %s." % (new, " ".join(part), "not queued (%s), brief %s" % (problem, path) if problem else "queued")
	return message


def _pending(found):
	"""(names, those which the queue does not have yet) of the parts of the recorded repeat of the joint review FOUND."""
	for row in results():
		if row.get("repeat") and row.get("batch") == found[0] and row.get("changes") == found[1]:
			return row["repeat"], [n for n in row.get("refused") or () if n in row["repeat"]]
	return [], []


def _queued(found, names, name):
	"""Take the part NAME, which the queue has now, off the open ones of the recorded repeat NAMES of the joint review FOUND."""
	def change(doc):
		for row in doc.get("runs", []):
			if row.get("repeat") == names and row.get("batch") == found[0] and row.get("changes") == found[1]:
				row["refused"] = [n for n in row.get("refused") or () if n != name]
				return doc
		return None
	PC.state_files().update_json(results_path(), change)


def _kb(size):
	"""SIZE bytes as text."""
	return "size unknown" if size is None else "%d KB" % -(-size // 1024)


def _repeat_on():
	"""False when `reviews.repeat_on_overrun` switches the automatic repeat off."""
	reviews = home.CONFIG.get("reviews")
	return not (isinstance(reviews, dict) and reviews.get("repeat_on_overrun") is False)
