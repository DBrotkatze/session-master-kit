"""Messages a question gets by itself when a linked task is completed, the links between tasks and questions, and promises of
a later message."""
import hashlib
import re

from smk.base import timefmt
from smk.base.errors import KitError
from smk.ledger import host
from smk.ledger import seen
from smk.ledger import merge
from smk.ledger import replay
from smk.ledger import store

# A master message that announces a later one. One list for the warning of q-reply / q-write and for q-promises.
PROMISES = tuple(re.compile(p, re.I | re.M) for p in (
	r"\bI(?:'ll| will)(?: also)? (?:update|post|report|write|show|tell|let you know|come back|send you|add the result)\b",
	r"\bI (?:report back|(?:write|report|post|add it) here)\b",
	r"\bI(?: will|'ll)? keep (?:this|the) question (?:updated|up to date)\b",
	r"\byou(?:'ll| will)? get (?:the |a )?(?:result|answer|report|numbers)\b",
	r"\b(?:I|this question|the question) (?:will )?comes? back\b",
	r"\bcomes (?:back (?:here|when|with|then)|on this question)\b",
	r"\bit comes with (?:SMK|version|release|the (?:next|other))\b",
	r"\b(?:is|are) being (?:built|made|written|repaired|corrected|tested|added|worked on)\b",
	r"^[ \t*_#>-]*Started\b[^\n:]{0,40}:",
))
# Q<n> in free task text. Not part of a word, path, version or range.
_FREE = re.compile(r"(?<![\w/.\-])Q([1-9]\d{0,4})(?![\w\-/]|\.\d)")
_TASK = re.compile(r"(?<![\w/.\-])T([1-9]\d*)(?![\w\-/]|\.\d)")
_VERSION = re.compile(r"(?<![\w.])\d+\.\d+\.\d+(?!\w|\.\d)")
_NOT_YET = re.compile(r"\bnot (?:yet )?(?:been )?(installed|released|published|deployed)\b", re.I)
_COMPLETING = ("done", "prerelease")
_REOPENING = ("reopen", "resume", "status", "pause", "postrelease")	# the task is not completed any more
RESULT_MAX = 1500


def promise(text):
	"""The line of TEXT that announces a later message, "" without one."""
	for pattern in PROMISES:
		match = pattern.search(text or "")
		if match:
			start = text.rfind("\n", 0, match.start()) + 1
			end = text.find("\n", match.end())
			return " ".join(text[start:end if end >= 0 else len(text)].split())[:200]
	return ""


def _numbers(value):
	"""Task or question numbers of a stored value: a number, "T5" / "Q5" or a list of them."""
	values = value if isinstance(value, (list, tuple)) else [value]
	return [int(m.group(1)) for v in values for m in [re.fullmatch(r"[TQ]?(\d+)", str(v))] if m]


def named_questions(text):
	"""Question numbers TEXT names as Q<n>; Q1 to Q4 only after the word "question" (quarters)."""
	for match in _FREE.finditer(text):
		q = int(match.group(1))
		if q > 4 or re.search(r"\bquestion\s+$", text[:match.start()], re.I):
			yield q


def links(events):
	"""{task number: set of question numbers} from every record that joins them. A Q<n> in the task text counts only for a task
	without any such record, for an existing question of its project; Q1 to Q4 only after the word "question" (quarters)."""
	out, texts, projects, questions = {}, {}, {}, {}
	for ev in events:
		if ev.get("kind") not in ("t", "q") or not str(ev.get("id")).isdigit():
			continue
		n, action = int(ev["id"]), ev.get("event")
		if ev["kind"] == "q":
			questions[n] = ev.get("project_id", "home")
			tasks = []
			if action == "add":
				tasks = _numbers(ev.get("blocks") or []) + _numbers(ev.get("task") or [])
			elif action == "answer":
				tasks = _numbers(ev.get("answer_tasks") or [])
			elif action == "handled":
				tasks = _numbers(ev.get("task") or [])
			for t in tasks:
				out.setdefault(t, set()).add(n)
			continue
		projects[n] = ev.get("project_id", "home")
		found = _numbers(ev.get("q") or []) if action in ("add", "link", "wait") else []
		found += [int(ref[1:]) for ref in ev.get("on") or () if re.fullmatch(r"Q\d+", str(ref))]
		if found:
			out.setdefault(n, set()).update(found)
		if action in ("add", "amend", "set"):
			texts.setdefault(n, []).extend(str(ev.get(k) or "") for k in ("title", "text"))
	for n, parts in texts.items():
		if out.get(n):
			continue
		for q in named_questions("\n".join(parts)):
			if questions.get(q) == projects[n]:
				out.setdefault(n, set()).add(q)
	return out


def completed(events):
	"""{task number: its latest result} of the tasks that are completed now: done or waiting for a release."""
	out = {}
	for ev in events:
		if ev.get("kind") != "t" or not str(ev.get("id")).isdigit():
			continue
		if ev.get("event") in _COMPLETING:
			out[int(ev["id"])] = ev.get("text") or ev.get("reason") or out.get(int(ev["id"]), "")
		elif ev.get("event") in _REOPENING:
			out.pop(int(ev["id"]), None)
	return out


def _titles(events):
	return {int(ev["id"]): ev["title"] for ev in events
	        if ev.get("kind") == "t" and ev.get("title") and str(ev.get("id")).isdigit()}


def _text(task, done, released, titles, asked):
	"""The message about the completion event DONE of TASK. ASKED: the task text."""
	title = titles.get(task, "")
	result = str(done.get("text") or done.get("reason") or "").strip()
	if len(result) > RESULT_MAX:
		result = result[:RESULT_MAX - 3] + "..."
	outcome = done.get("outcome")
	other = _numbers(done.get("superseded_by") or done.get("duplicate_of") or [])
	head = f'T{task} "{title}": '
	if outcome in ("superseded", "duplicate"):
		what = "superseded by" if outcome == "superseded" else "closed as a duplicate of"
		by = f' T{other[0]} "{titles.get(other[0], "")}"' if other else " another task"
		return f"{head}{what}{by}.\n{result}".rstrip()
	if outcome == "cancelled":
		return f"{head}dropped, not completed. No task replaces it.\n{result}".rstrip()
	if outcome == "failed":
		return f"{head}ended as failed.\n{result}".rstrip()
	state = "released." if released else "completed, waiting for a release." if done["event"] == "prerelease" else "completed."
	lines = [head + state]
	if result:
		lines.append("Result: " + result)
	if not released:
		note = "Completed does not mean released or installed."
		version = _VERSION.search(f"{title}\n{asked}\n{result}")
		if version:
			note += f" The task names version {version.group(0)}."
		pending = _NOT_YET.search(result)
		if pending:
			note += f" The result says it is not {pending.group(1).lower()} yet."
		lines.append(note)
	return "\n".join(lines)


def for_events(old, evs):
	"""The notice events that belong to the completions in EVS, worked out under the ledger lock from the ledger OLD and written
	with them in one step. One message per task, question and result; a release adds none after an earlier one."""
	done = [ev for ev in evs if ev.get("kind") == "t" and ev.get("event") in _COMPLETING
	        and not ev.get("imported") and not ev.get("quiet_questions")]
	released = {int(ev["id"]) for ev in evs if ev.get("kind") == "t" and ev.get("event") == "release"}
	only = {}	# a task completed before this link: its result goes to the question whose message makes the link
	for ev in evs:
		if ev.get("kind") == "t" and ev.get("event") == "link" and ev.get("answers"):
			only.setdefault(int(ev["id"]), set()).update(_numbers(ev["q"]))
	if only:
		last = {}
		wanted = only.keys() & completed(old).keys()
		for ev in old:
			if ev.get("kind") == "t" and ev.get("event") in (*_COMPLETING, "release") and int(ev["id"]) in wanted:
				if ev["event"] == "release":
					released.add(int(ev["id"]))
				else:
					last[int(ev["id"])] = ev
					released.discard(int(ev["id"]))
		done += [ev for ev in last.values() if not ev.get("quiet_questions")]
	if not done:
		return []
	events = list(old) + list(evs)
	merged = merge.direct(events)	# the message about a task of a merged question goes where that question went
	found = {task: {merge.root(merged, q) for q in qs} for task, qs in links(events).items()}
	if not any(found.get(int(ev["id"])) for ev in done):
		return []
	sent = {(int(ev["id"]), ev.get("key", "")) for ev in old if ev.get("kind") == "q" and ev.get("event") == "notice"}
	known = {int(ev["id"]) for ev in old if ev.get("kind") == "q" and ev.get("event") in ("add", "ask")}
	titles = _titles(events)
	asked = {int(ev["id"]): str(ev.get("text", "")) for ev in events if ev.get("kind") == "t" and ev.get("event") == "add"}
	out = []
	for ev in done:
		task = int(ev["id"])
		mark = "\0".join(str(ev.get(k) or "") for k in ("text", "reason", "outcome", "superseded_by", "duplicate_of"))
		key = f"T{task}-{hashlib.sha256(mark.encode()).hexdigest()[:10]}"
		for q in sorted(found.get(task, set()) & known & only.get(task, known)):
			if (q, key) in sent or task in released and any(n == q and k.startswith(f"T{task}-") for n, k in sent):
				continue
			sent.add((q, key))
			out.append({"kind": "q", "id": q, "event": "notice", "key": key, "task": task,
			            "text": _text(task, ev, task in released, titles, asked.get(task, ""))})
	return out


def open_links(n, events):
	"""The linked tasks of question N that are not completed."""
	done = completed(events)
	return sorted(t for t, qs in links(events).items() if n in qs and t not in done)


def check_tasks(numbers):
	"""Refuse --task numbers that are no task, before the message is written."""
	known = {int(ev["id"]) for ev in store.ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "add"}
	for t in numbers:
		if t not in known:
			raise KitError(f"--task: no such task T{t}; nothing written")


def _link_events(n, tasks):
	return [{"kind": "t", "id": t, "event": "link", "date": timefmt.format_local(fmt="%Y-%m-%d"), "q": [n], "answers": True} for t in tasks]


def _linked(n, tasks):
	from smk.ledger import views
	for t in tasks:
		print(f"T{t} linked to Q{n}")
	if tasks:
		views.write_view("q", "t")	# one refresh: the task list needs the replayed questions


def _results(events, n, tasks):
	"""True when question N holds the result of one of TASKS."""
	return any(ev.get("kind") == "q" and ev.get("event") == "notice" and int(ev["id"]) == n and ev.get("task") in tasks for ev in events)


def _warn(n, text, tasks):
	line = promise(text)
	events = store.ledger_events(False)
	if line and not _results(events, n, tasks) and not open_links(n, events):
		print(f'WARNING: Q{n} promises a later message ("{line}") but no open task is linked, so none will come: '
		      f"master.py t-link N --q {n} (or --task N on q-reply / q-write)")


def after_message(n, text, tasks):
	"""After a master message into question N: link the TASKS it names, else warn about a promise nothing will keep."""
	if tasks:
		from smk.ledger import append	# append imports this module
		append.ledger_append(_link_events(n, tasks))
		_linked(n, tasks)
	_warn(n, text, tasks)


def q_promises(project=None):
	"""Print the questions whose last master message is a promise and whose linked tasks are all completed, or which have none."""
	events = store.ledger_events(False)
	found, done, titles = links(events), completed(events), _titles(events)
	count = 0
	for n, thread in sorted(replay.question_threads(events).items()):
		if project is not None and project not in (thread.get("project_id", "home"), thread.get("project")):
			continue
		message = thread.get("written", (0, None))[1]	# an edit of an older message counts from the edit
		line = promise(message["text"]) if message and not message.get("auto") else ""
		if not line:
			continue
		linked = {t for t, qs in found.items() if n in qs}
		if any(t not in done for t in linked):
			continue
		tasks = linked | {int(t) for t in _TASK.findall(message["text"]) if int(t) in titles}
		count += 1
		print(f"Q{n} [{thread.get('project_id') or thread.get('project') or 'home'}] {thread['title']} | {message['time'][:10]} | turn {thread['turn']}\n  promise: {line}")
		for t in sorted(tasks):
			print(f"  T{t} {titles.get(t, '')} -> {' '.join(str(done.get(t, 'not completed')).split())[:600]}")
		if not linked:
			print("  no task linked")
	print(f"{count} question(s) with an open promise")


def q_message(n, text, tasks=(), also=()):
	"""Write TEXT into question N as a plain message: unread for the author, the turn and an open choice stay as they are. The links to
	TASKS and the events ALSO are part of the same write."""
	if not text.strip() or len(text) > 4000 or "\0" in text:
		raise KitError("A message needs 1 to 4000 characters.")
	seen.refuse([n])
	thread = replay.question_threads(store.ledger_events(False)).get(n)
	if not thread:
		raise KitError(f"Q{n} not found")
	if any(m.get("notice") and m["text"] == text for m in thread["messages"]):
		raise KitError(f"Q{n} already has this message; nothing written")
	key = "N-" + hashlib.sha256(text.encode()).hexdigest()[:10]
	from smk.ledger import append, places, revisions, views	# append imports this module

	def unsaved():
		"""Another writer can have saved the same message since the look above; checked under the ledger lock."""
		if f"Q{n}/notice/{key}" in revisions.load(places.ledger_path()).values:
			raise KitError(f"Q{n} already has this message; nothing written")

	append.ledger_append([{"kind": "q", "id": n, "event": "notice", "key": key, "text": text}, *_link_events(n, tasks), *also], condition=unsaved)
	if not tasks:	# else the links refresh it with the task list
		views.write_view("q")
	print(f"Q{n} saved (state unchanged)")
	_linked(n, tasks)
	_warn(n, text, tasks)
