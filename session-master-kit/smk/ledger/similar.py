"""Similar questions, offered for a merge. A write only notes the number of its question; the lists, kept in the state folder, are made
afterwards by the dashboard's background worker while a page is open, or by q-similar: a list costs a replay of the whole ledger, which
a write does not pay. Opening a question only reads. Shared linked tasks and shared words count first; the worker then adds the local
embeddings of the question search. An entry of the master (q-similar) is a ledger event and comes first."""
from collections import Counter
import math
import os
import re

from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import store
from smk.ledger import merge

SHOWN = 5
WORDS_MIN = 0.15	# cosine of the weighted words from which two questions count as similar
MEANING_MIN = 0.6	# cosine of the embeddings
TEXT_PART = 1500	# characters of the first and of the latest message which are compared
# Writes after which a question may resemble other ones.
CHANGES = ("add", "ask", "reply", "followup", "answer", "reopen", "edit", "set", "merge")


def _path():
	return os.path.join(host.up("STATE"), "question-similar.json")


def load():
	status, data, _ = PC.state_files().load_json(_path(), dict)
	return data if status != "missing" and data else {}


def _update(change):
	with open(_path() + ".lock", "a+") as lock:
		host.up("lock_ex")(lock)
		data = load()
		change(data)
		PC.state_files().write_json(_path(), data)


def parts(thread):
	"""(heading, first message, latest message) of THREAD: what is compared."""
	texts = [m["text"] for m in thread["messages"] if not m.get("notice")] or [""]
	return (thread.get("title", "") + " " + thread.get("topic", "")).strip(), texts[0][:TEXT_PART], texts[-1][:TEXT_PART]


def _words(thread):
	heading, first, latest = parts(thread)
	found = Counter()
	for text, weight in ((heading, 3), (first, 1), (latest, 1)):
		for word in re.findall(r"\w{3,}", text.casefold()):
			found[word] += weight
	return found


def _tasks(events):
	"""{question: its linked tasks}."""
	from smk.ledger import notices
	out = {}
	for task, questions in notices.links(events).items():
		for q in questions:
			out.setdefault(q, set()).add(task)
	return out


def scores(n, threads, links, tasks, documents, meaning=None):
	"""{other question: score} of the questions which may be merged with question N and resemble it. MEANING(a, b) is the cosine of
	the embeddings or None."""
	mine = documents[n]
	found = {}
	for m, theirs in documents.items():
		if merge.refusal(links, threads, n, m):
			continue
		shared = tasks.get(n, set()) & tasks.get(m, set())
		# Rare words weigh more: a word of every question says nothing.
		product = sum(mine[w] * theirs[w] * mine.idf[w] ** 2 for w in mine.counts.keys() & theirs.counts.keys())
		words = product / (mine.length * theirs.length) if product else 0.0
		close = meaning(n, m) if meaning else None
		if shared or words >= WORDS_MIN or (close or 0) >= MEANING_MIN:
			found[m] = round(2 * min(len(shared), 3) + words + 2 * max(0.0, (close or 0) - MEANING_MIN / 2), 4)
	return found


class _Document:
	"""The words of one question and the length of its weighted vector."""

	def __init__(self, counts, idf):
		self.counts, self.idf = counts, idf
		self.length = math.sqrt(sum((c * idf[w]) ** 2 for w, c in counts.items())) or 1.0

	def __getitem__(self, word):
		return self.counts[word]


def _documents(threads, links):
	counts = {n: _words(thread) for n, thread in threads.items() if n not in links}
	frequency = Counter(w for c in counts.values() for w in c)
	size = len(counts)
	idf = {w: math.log(1 + size / df) for w, df in frequency.items()}
	return {n: _Document(c, idf) for n, c in counts.items()}


def refresh(numbers, events=None, meaning=None):
	"""Make the lists of the questions NUMBERS again and bring those questions up to date in the lists of the others."""
	from smk.ledger import replay
	events = store.ledger_events(False) if events is None else events
	threads = replay.question_threads(events)
	links = merge.direct(events)
	documents = _documents(threads, links)
	tasks = _tasks(events)
	found = {n: scores(n, threads, links, tasks, documents, meaning) for n in numbers if n in documents}

	def head(n):
		"""What an opened question shows of question N, so that it reads no other question."""
		return {"title": threads[n].get("title", ""), "project": merge.project_of(threads[n])}

	def change(data):
		for n in numbers:
			data.pop(str(n), None)
		for row in data.values():	# their entries for these questions are made again below
			row["items"] = [item for item in row["items"] if item[0] not in numbers]
		for n, others in found.items():
			best = sorted(others.items(), key=lambda item: (-item[1], -item[0]))
			data[str(n)] = {**head(n), "revision": threads[n]["revision"], "semantic": meaning is not None, "items": [list(x) for x in best[:SHOWN * 2]]}
			for m, score in others.items():
				row = data.setdefault(str(m), {**head(m), "revision": threads[m]["revision"], "semantic": False, "items": []})
				if m not in found:
					row["items"] = sorted([*row["items"], [n, score]], key=lambda item: (-item[1], -item[0]))[:SHOWN * 2]
	_update(change)


def after_write(events):
	"""Called after a ledger write with its events: note the questions whose lists are now old. A failure never fails the write."""
	numbers = {int(ev["id"]) for ev in events if ev.get("kind") == "q" and ev.get("event") in CHANGES
	           and not ev.get("imported") and str(ev.get("id")).isdigit()}
	if numbers:
		try:
			_note(numbers)
		except Exception as ex:
			print(f"WARNING: the list of similar questions was not updated: {ex}")


def _noted():
	return os.path.join(host.up("STATE"), "question-similar.todo")


def _note(numbers):
	with open(_path() + ".lock", "a+") as lock:
		host.up("lock_ex")(lock)
		with open(_noted(), "a") as f:
			f.write("".join(f"{n}\n" for n in numbers))


def drain():
	"""Make the lists of the noted questions. One caller at a time, so an older replay never replaces a newer one; numbers whose
	lists could not be made stay noted."""
	if not os.path.exists(_noted()) and not os.path.exists(_noted() + ".lock"):
		return
	with open(_noted() + ".lock", "a+") as only:
		host.up("lock_ex")(only)
		with open(_path() + ".lock", "a+") as lock:
			host.up("lock_ex")(lock)
			try:
				with open(_noted()) as f:
					numbers = {int(line) for line in f if line.strip().isdigit()}
				os.remove(_noted())
			except FileNotFoundError:
				return
		try:
			refresh(numbers)
		except Exception:
			_note(numbers)
			raise


def master_entries(events, n):
	"""{other question: reason} which the master named for question N, or for which it named N."""
	found = {}
	for ev in events:
		if ev.get("kind") != "q" or ev.get("event") != "similar":
			continue
		a, b = int(ev["id"]), int(ev["other"])
		other = b if a == n else a if b == n else None
		if other is not None:
			if ev.get("reason"):
				found[other] = ev["reason"]
			else:
				found.pop(other, None)
	return found


def stored_entries():
	"""The master's entries of the ledger as it is now, read from their records alone."""
	from smk.ledger import places, revisions
	state = revisions.load(places.ledger_path())
	rows = sorted((value.get("order", [0, 0]), int(match[1]), value) for key, value in state.values.items()
	              for match in [re.match(r"Q(\d+)/similar/", key)] if match)
	return [dict(value, kind="q", id=n, event="similar") for _, n, value in rows]


def shown(n):
	"""Up to five questions to offer for a merge with question N: [{"id", "title", "reason"}], entries of the master first.
	Only reads what was made when the questions were written; no other question is replayed."""
	from smk.ledger import places
	if not places.ledger_mode():
		return []
	links = merge.stored()
	if n in links:
		return []
	named = master_entries(stored_entries(), n)
	data = load()
	mine = data.get(str(n), {})
	listed = [m for m, _ in mine.get("items", [])]
	rows = []
	for m in [*named, *(m for m in listed if m not in named)]:
		other = data.get(str(m), {})
		if m in links or "title" not in other or None not in (mine.get("project"), other.get("project")) and mine["project"] != other["project"]:
			continue
		rows.append({"id": m, "title": other["title"], "reason": named.get(m, "")})
	return rows[:SHOWN]


def name(n, other, reason):
	"""q-similar: the master names question OTHER as similar to N for REASON; an empty reason takes the entry back."""
	from smk.ledger import append, chat
	events = store.ledger_events(False)
	threads = chat.question_snapshot()[3]
	why = merge.refusal(merge.direct(events), threads, n, other)
	if why:
		from smk.base.errors import KitError
		raise KitError(why)
	append.ledger_append([{"kind": "q", "id": n, "event": "similar", "other": other, "reason": reason.strip()}])
	refresh({n, other})	# their titles, also of questions not written since the lists exist
	print(f"Q{n}: similar question Q{other} " + ("saved" if reason.strip() else "removed"))
