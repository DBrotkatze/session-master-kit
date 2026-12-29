"""Similar questions, offered for a merge. A write only notes the number of its question; the lists, kept in the state folder, are made
afterwards by the dashboard's background worker while a page is open, or by q-similar: a list costs a replay of the whole ledger, which
a write does not pay. Opening a question only reads. Shared linked tasks and shared words count first; the worker then adds the local
embeddings of the question search. An entry of the master (q-similar) is a ledger event and comes first."""
from collections import Counter
import math
import os
import re

from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.ledger import host
from smk.ledger import store
from smk.ledger import merge
from smk.project import settings

SHOWN = 5
WORDS_MIN = 0.15	# cosine of the weighted words from which two questions count as similar
MEANING_MIN = 0.6	# cosine of the embeddings
TEXT_PART = 1500	# characters of the first and of the latest message which are compared
AGE_DAYS = 7	# a question last updated longer than this before the oldest merged question is not suggested
# Writes after which a question may resemble other ones.
CHANGES = ("add", "ask", "reply", "followup", "answer", "reopen", "edit", "set", "merge")


def _path():
	return os.path.join(host.up("STATE"), "question-similar.json")


def load():
	status, data, _ = PC.state_files().load_json(_path(), dict)
	# a damaged row is no row: the next refresh of its question makes it again
	return {n: row for n, row in data.items() if isinstance(row, dict) and isinstance(row.get("revision", 0), int)} \
	       if status != "missing" and data else {}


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


def last_update(thread):
	"""Epoch seconds of the newest message of the author or the master, None when no message has a time."""
	times = [timefmt.parse_local(m["time"]) for m in thread["messages"] if not m.get("notice")]
	return max((t for t in times if t is not None), default=None)


def _recent(n, m, links, lasts):
	"""Whether question M is recent enough to be offered for N: at most AGE_DAYS older than the oldest last update among N and the
	questions merged into it. LASTS: {question: last update}."""
	known = [lasts[q] for q in (n, *merge.members(links, n)) if lasts.get(q) is not None]
	return not known or lasts.get(m) is not None and lasts[m] >= min(known) - AGE_DAYS * 86400


def min_score():
	"""Setting questions.similar_min_score, read from the settings files at every call, so that a change needs no restart. A pair
	compared by embeddings is not suggested below it; word scores are on another scale and are not cut by it."""
	section = host.up("P").load_config(host.up("PROJECT"), host.up("KIT_DIR")).get("questions")
	return settings.checked("questions.similar_min_score", section.get("similar_min_score") if isinstance(section, dict) else None)


def _cut(items):
	"""The stored entries [question, score, compared by embeddings] of ITEMS: the best SHOWN * 2 of either kind, whatever the minimum
	is now, so that a lower one finds them and embedding pairs below it push no words-only pair out."""
	kept, count = [], [0, 0]
	for item in sorted(items, key=lambda item: (-item[1], -item[0])):
		if count[item[2]] < SHOWN * 2:
			count[item[2]] += 1
			kept.append(item)
	return kept


def _tasks(events):
	"""{question: its linked tasks}."""
	from smk.ledger import notices
	out = {}
	for task, questions in notices.links(events).items():
		for q in questions:
			out.setdefault(q, set()).add(task)
	return out


def scores(n, threads, links, tasks, documents, meaning=None):
	"""{other question: [score, compared by embeddings]} of the questions which may be merged with question N and resemble it. MEANING(a, b)
	is the cosine of the embeddings or None."""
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
			found[m] = [round(2 * min(len(shared), 3) + words + 2 * max(0.0, (close or 0) - MEANING_MIN / 2), 4), int(close is not None)]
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


def refresh(numbers, events=None, meaning=None, final=False):
	"""Make the lists of the questions NUMBERS again and bring those questions up to date in the lists of the others. Lists which an
	older version made (no "last", two fields an entry) are all made again here, before any part of one is read; without MEANING
	they stay marked "embed" until a call with it. A question which another caller has made from a later revision meanwhile is read again
	and made from that; FINAL: this is that second time."""
	from smk.ledger import replay
	asked = set(numbers)
	old = {int(n) for n, row in load().items() if "last" not in row}
	numbers = asked | old
	events = store.ledger_events(False) if events is None else events
	threads = replay.question_threads(events)
	links = merge.direct(events)
	documents = _documents(threads, links)
	asked |= {merge.root(links, n) for n in asked}	# a merge moves the limit of the question merged into
	numbers = asked | old | {merge.root(links, n) for n in old}
	lasts = {n: last_update(thread) for n, thread in threads.items()}
	tasks = _tasks(events)
	found = {n: scores(n, threads, links, tasks, documents, meaning) for n in numbers if n in documents}

	def head(n):
		"""What an opened question shows of question N, so that it reads no other question."""
		return {"title": threads[n].get("title", ""), "project": merge.project_of(threads[n])}

	late = set()

	def change(data):
		# also the second time: a list of a later revision is never replaced
		late.update(n for n in asked if n in threads and data.get(str(n), {}).get("revision", 0) > threads[n]["revision"])
		# a list which was old only, and which another caller has made again since it was read, keeps that newer one
		done = late | {n for n in numbers - asked if "last" in data.get(str(n), {})}
		numbers.difference_update(done)
		for n in done:
			found.pop(n, None)
		# another caller has read later events of these: their last updates stay
		known = {key: row["last"] for key, row in data.items() if int(key) in threads and row.get("last")
		         and row.get("revision", 0) > threads[int(key)]["revision"]}
		again = set() if meaning else {n for n in numbers if str(n) in data and ("last" not in data[str(n)] or data[str(n)].get("embed"))}
		for n in numbers:
			data.pop(str(n), None)
		for row in data.values():	# their entries for these questions are made again below
			row["items"] = [item for item in row["items"] if item[0] not in numbers]
		for n, others in found.items():
			best = _cut([m, *found_as] for m, found_as in others.items() if _recent(n, m, links, lasts))
			data[str(n)] = {**head(n), "revision": threads[n]["revision"], "semantic": meaning is not None, "items": best}
			if n in again:
				data[str(n)]["embed"] = True
			for m, found_as in others.items():
				row = data.setdefault(str(m), {**head(m), "revision": threads[m]["revision"], "semantic": False, "items": []})
				if m not in found:
					row["items"] = _cut(item for item in [*row["items"], [n, *found_as]] if _recent(m, item[0], links, lasts))
		for m in links:	# never offered, but their last updates set the limit
			if m in threads:
				data.setdefault(str(m), {**head(m), "revision": threads[m]["revision"], "semantic": False, "items": []})
		newest = max(lasts, default=0)
		for key in list(data):
			if int(key) in lasts:
				data[key]["last"] = known.get(key, lasts[int(key)])
			elif int(key) <= newest:	# not in the live ledger any more: nothing can be merged with it (a later one was added since EVENTS)
				del data[key]
	_update(change)
	if late and not final:
		refresh(late, None, meaning, True)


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


def drain(older=None):
	"""Make the lists of the noted questions, and of those whose lists an older version made. One caller at a time, so an older
	replay never replaces a newer one; numbers whose lists could not be made stay noted. OLDER (a set) receives the numbers of the
	remade older lists which still wait for their embeddings."""
	data = load()
	old = {int(n) for n, row in data.items() if "last" not in row}
	if old or os.path.exists(_noted()) or os.path.exists(_noted() + ".lock"):
		with open(_noted() + ".lock", "a+") as only:
			host.up("lock_ex")(only)
			numbers = set()	# refresh() adds the old lists itself, and sees whether they are still old
			with open(_path() + ".lock", "a+") as lock:
				host.up("lock_ex")(lock)
				try:
					with open(_noted()) as f:
						numbers |= {int(line) for line in f if line.strip().isdigit()}
					os.remove(_noted())
				except FileNotFoundError:
					pass
			if numbers or old:
				try:
					refresh(numbers)
				except Exception:
					_note(numbers)
					raise
				data = load()
	if older is not None:
		older |= {int(n) for n, row in data.items() if row.get("embed")}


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
	if "last" not in mine:	# made by an older version: the background worker makes it again
		return []
	limit = min_score()
	listed = [m for m, score, compared in mine.get("items", []) if not compared or score >= limit]
	lasts = {int(key): row.get("last") for key, row in data.items()}
	rows = []
	for m in [*named, *(m for m in listed if m not in named)]:
		other = data.get(str(m), {})
		if m in links or "title" not in other or not _recent(n, m, links, lasts) or None not in (mine.get("project"), other.get("project")) and mine["project"] != other["project"]:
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
	if reason.strip():
		lasts = {int(key): row.get("last") for key, row in load().items()}
		for a, b in ((n, other), (other, n)):
			if not _recent(a, b, merge.stored(), lasts):
				print(f"Q{b} is not offered in Q{a}: its last update is more than {AGE_DAYS} days before the oldest of Q{a}.")
