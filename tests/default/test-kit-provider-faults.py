#!/usr/bin/env python3
"""Provider readers with damaged, replaced and growing files: saved compactions, notices of a parent transcript, usage figures, sub-agents,
the project a transcript names, limits of a brief, hook arguments and settings; and that shared reads give the same results.
Usage: python3 -I test-kit-provider-faults.py [KIT_ROOT]"""
import contextlib
import json
import os
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import providers as P  # noqa: E402
import provider_quota as Q  # noqa: E402
from smk.base import once, reuse  # noqa: E402
from smk.project import config, names  # noqa: E402
from smk.providers import discovery, files, limits, protocol, transcripts  # noqa: E402
CLAUDE, GEMINI = P.get_provider("claude"), P.get_provider("gemini")
NOW = 1800000000


def stamp(epoch):
	"""A transcript time."""
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def lines(*rows):
	"""JSON lines."""
	return "".join(json.dumps(r) + "\n" for r in rows)


class Base(unittest.TestCase):
	"""A folder per test."""

	def setUp(self):
		"""Make the folder."""
		self.dir = os.path.realpath(tkit.temp_dir("kit-providers-"))
		self.path = os.path.join(self.dir, "file.jsonl")

	def write(self, text, mode="w", path=None):
		"""Write TEXT."""
		with open(path or self.path, mode, encoding="utf-8", newline="") as f:
			f.write(text)

	def swap(self, text):
		"""Put another file with TEXT in the place of the old one."""
		self.write(text, path=self.path + ".new")
		os.replace(self.path + ".new", self.path)


class Notices(Base):
	"""The end notices of sub-agents in the transcript of their parent."""

	def note(self, aid, ago=100):
		"""One notice."""
		return dict(type="queue-operation", operation="enqueue", timestamp=stamp(NOW - ago), content="<task-id>%s</task-id>\n<status>completed</status>" % aid)

	def ask(self, *ids):
		"""The ids of IDS with a notice, by the reader that has read before and by a new one, which must agree."""
		wanted = dict.fromkeys(ids, NOW - 400)
		warm = CLAUDE._native_notices(self.path, wanted, chunk=512)
		kept = CLAUDE.__dict__.pop("_notice_cache")
		self.assertEqual(warm, CLAUDE._native_notices(self.path, wanted, chunk=512))
		CLAUDE._notice_cache = kept
		return "".join(sorted(warm))

	def test_an_id_that_is_asked_for_later(self):
		"""Its notice is found also in the part read before, and one written while nobody asked for it."""
		self.write(lines(self.note("a"), self.note("b"), *[self.note("z%d" % n) for n in range(30)]))
		self.assertEqual(self.ask("a"), "a")
		self.assertEqual(self.ask("a", "b", "c"), "ab")
		self.write(lines(self.note("c", 50)), "a")
		self.assertEqual(self.ask("d"), "")
		self.assertEqual(self.ask("a", "c", "d"), "ac")
		half = lines(self.note("d", 20))
		self.write(half[:70], "a")
		self.assertEqual(self.ask("d"), "")
		self.write(half[70:], "a")
		self.assertEqual(self.ask("d"), "d")

	def test_nothing_is_read_twice(self):
		"""An unchanged file is not searched again for an id without a notice; after an addition only the new part is."""
		self.write(lines(*[self.note("z%d" % n) for n in range(100)]))
		self.ask("a")
		seen, real = [], P._iso_to_epoch
		with patch.object(CLAUDE, "P", SimpleNamespace(_iso_to_epoch=lambda s: (seen.append(s), real(s))[1])):
			CLAUDE._native_notices(self.path, dict(a=NOW - 400))
			self.assertEqual(seen, [])
			self.write(lines(self.note("a")), "a")
			self.assertEqual(len(CLAUDE._native_notices(self.path, dict(a=NOW - 400))), 1)
			self.assertEqual(len(seen), 1)

	def test_another_file_in_its_place(self):
		"""Notices of the old file do not count for a file of the same size, a longer, a shorter or a rewritten one."""
		old, new = lines(self.note("a"), self.note("b")), lines(self.note("c"), self.note("d"))
		for text in (new, new + new, new[:len(new) // 2]):
			self.swap(old)	# a rewrite of the same size within one tick of the file clock cannot be seen
			self.assertEqual(self.ask("a", "b"), "ab")
			self.swap(text)
			self.assertEqual(self.ask("a", "b"), "")
		self.swap(old)
		self.assertEqual(self.ask("a", "b"), "ab")
		self.write(new)	# the same inode and size
		os.utime(self.path, (NOW, NOW))
		self.assertEqual(self.ask("a", "b"), "")

	def test_a_file_that_grew_by_a_rewrite(self):
		"""The same file with other, longer content is searched as a new one."""
		self.write(lines(self.note("a"), self.note("b")))
		self.assertEqual(self.ask("a", "b"), "ab")
		self.write(lines(self.note("c"), self.note("d"), self.note("e")))
		self.assertEqual(self.ask("a", "b", "c"), "c")

	def test_few_parents_are_kept(self):
		"""The oldest ones go."""
		for n in range(70):
			path = os.path.join(self.dir, "%d.jsonl" % n)
			self.write(lines(self.note("a")), path=path)
			CLAUDE._native_notices(path, dict(a=NOW - 400))
		self.assertEqual(len(CLAUDE._notice_cache), 64)
		self.assertIn(path, CLAUDE._notice_cache)


class Compactions(Base):
	"""The entries saved in the kit's log."""

	def test_a_saved_time_that_is_no_date(self):
		"""It is left out and not saved again; the others stay, also the time 0, and a later hook pair is added."""
		rows = [dict(event="history", provider="claude", session_id="s", timestamp=t, kind="auto") for t in (stamp(0), stamp(NOW), "", "yesterday", "zzz")]
		self.write(lines(*rows, dict(event="post", session_id="s", ts=NOW + 30), dict(event="post", session_id="s", ts=NOW + 500)))
		found = CLAUDE.logged_compactions("s", self.path)
		self.assertEqual([P._iso_to_epoch(e["timestamp"]) for e in found], [0, NOW, NOW + 500])
		bad = [dict(CLAUDE._compaction_detail(t), kind="auto") for t in ("zzz", stamp(NOW), stamp(NOW + 900))]
		self.assertEqual([r["timestamp"] for r in CLAUDE.compactions_to_save(self.path, "s", bad)], [stamp(NOW + 900)])

	def asked(self, *rows):
		"""The (time, kind) of the compactions after ROWS of the log about compactions the session asked for."""
		self.write(lines(*[dict(dict(event="self", provider="claude", session_id="s"), **r) for r in rows]))
		return [(P._iso_to_epoch(e["timestamp"]), e["kind"]) for e in CLAUDE.logged_compactions("s", self.path) or ()]

	def test_a_damaged_row_of_an_asked_compaction(self):
		"""A start that is no time costs its row only, an end that is none counts as the start; a longer repaired file is read anew."""
		good = dict(ts=NOW, end=NOW + 9, event="safety-net")
		for bad in ("soon", None, True, [1], float("inf"), float("nan"), 1e300):
			with self.subTest(bad=bad):
				self.assertEqual(self.asked(dict(ts=bad), good), [(NOW + 9, "safety-net")])
				self.assertEqual(self.asked(dict(ts=NOW - 900, end=bad), good), [(NOW - 900, "self"), (NOW + 9, "safety-net")])
		self.assertEqual(self.asked(dict(ts=NOW)), [(NOW, "self")])
		self.assertEqual(self.asked(dict(ts=NOW + 70, note="x" * 400)), [(NOW + 70, "self")])


class Usage(Base):
	"""Usage figures of the hosts."""

	def limit(self, *more):
		"""What the transcripts say after a limit error and MORE records: "none" or the rest in percent."""
		folder = os.path.join(self.dir, "projects", "p")
		os.makedirs(folder, exist_ok=True)
		self.write(lines(dict(type="error", error="rate_limit", timestamp=stamp(NOW - 60)), *more), path=os.path.join(folder, "s.jsonl"))
		os.utime(os.path.join(folder, "s.jsonl"), (NOW, NOW))
		with patch.dict(os.environ, CLAUDE_CONFIG_DIR=self.dir):
			return (CLAUDE._probe_claude_native(Q, NOW) or {}).get("remaining_pct")

	def test_a_damaged_token_count(self):
		"""It costs its own record only and is no proof that the limit is over."""
		turn = lambda count, ago: dict(type="assistant", timestamp=stamp(NOW - ago), message=dict(usage=dict(input_tokens=count)))
		self.assertEqual(self.limit(), 0.0)
		for bad in ("?", [1], {"n": 1}, float("inf"), None):
			self.assertEqual(self.limit(turn(bad, 30)), 0.0, bad)
			self.assertNotEqual(self.limit(turn(bad, 30), turn(5, 20)), 0.0, bad)

	def refresh(self, answer, during=None, auth=False):
		"""The saved document after a refresh whose command gives ANSWER (None = it fails) while another program writes DURING."""
		path = os.path.join(self.dir, "claude-statusline.json")
		self.write(json.dumps(dict(fetched_at=NOW - 9000, windows=[dict(used_pct=5)])), path=path)

		def run(*_a, **_k):
			"""The command."""
			if during:
				self.write(json.dumps(during), path=path)
			if answer is None:
				raise OSError("invented")
			return SimpleNamespace(stdout='{"result": "x"}', stderr="")
		quota = SimpleNamespace(cache_only=lambda: False, PC=SimpleNamespace(run_shell_capture=run), _auth_error=lambda *_a: auth)
		with patch("shutil.which", return_value="claude"), patch.object(CLAUDE, "_parse_usage_text", lambda *_a: answer):
			said = CLAUDE._refresh_claude_usage(quota, self.dir, {}, NOW)
		with open(path, encoding="utf-8") as f:
			doc = json.load(f)
		return [w["used_pct"] for w in doc.get("windows") or ()], doc.get("checked_at"), (said or {}).get("status")

	def test_a_newer_reading_during_the_refresh(self):
		"""It stays, whatever the command says; without one the answer of the command counts."""
		newer, older = (dict(fetched_at=NOW + n, windows=[dict(used_pct=95)]) for n in (20, -5000))
		answer = [dict(used_pct=40)]
		self.assertEqual(self.refresh(None, newer), ([95], NOW, None))
		self.assertEqual(self.refresh(answer, newer), ([95], NOW, None))
		self.assertEqual(self.refresh(answer, newer, auth=True), ([95], NOW, "login_required"))
		self.assertEqual(self.refresh(answer, older), ([40], None, None))
		self.assertEqual(self.refresh(answer), ([40], None, None))
		self.assertEqual(self.refresh(None), ([5], NOW, None))
		self.assertEqual(self.refresh(answer, auth=True), ([], NOW, "login_required"))

	def test_a_number_that_is_none(self):
		"""NaN and infinity are no reading; the ends of the range are."""
		def rest(**bucket):
			"""The remaining percent of one bucket."""
			doc = dict(command=dict(data=dict(groups=[dict(name="Gemini", buckets=[dict(bucket, id="gemini", window="5h")])])))
			return (GEMINI._parse_agy_usage_json(Q, json.dumps(doc), NOW) or {}).get("remaining_pct")
		for bad in ("NaN", float("nan"), "inf", "-inf", float("inf"), 10 ** 400, "x", [1]):
			self.assertEqual((rest(remaining_fraction=bad), rest(remaining_pct=bad)), (None, None), bad)
		self.assertEqual([rest(remaining_fraction=n) for n in (0, 0.02, 1, 7)], [0, 2, 100, 100])
		self.assertEqual([rest(remaining_pct=n) for n in (0, "2", 100)], [0, 2, 100])


class Transcripts(Base):
	"""Which project a transcript belongs to, and its sub-agents."""

	def test_a_failed_read_is_not_kept(self):
		"""The next request finds the sub-agent; a file without one is read once."""
		self.write('{"conversationId": "0123456789ab"}\n')
		real, fail = open, [True]

		def flaky(path, *a, **k):
			"""open() that fails once for the transcript."""
			if path == self.path and fail and fail.pop():
				raise PermissionError(path)
			return real(path, *a, **k)
		with reuse.on(), patch("builtins.open", flaky):
			self.assertEqual([GEMINI._subagent_ids(self.path) for _ in range(2)], [[], ["0123456789ab"]])
		self.swap("{}\n")
		reads = []
		with reuse.on(), patch.object(GEMINI, "_read_subagent_ids", lambda path: reads.append(path) or []):
			self.assertEqual([GEMINI._subagent_ids(self.path) for _ in range(3)], [[]] * 3)
		self.assertEqual(len(reads), 1)

	def test_the_mention_of_a_project(self):
		"""A match at the end of the text ends when the name goes on; a rewritten file of the same size is read again."""
		proj = os.path.abspath("/x/proj")	# with a drive or a share on Windows, as a program writes it
		with patch.dict(discovery._PROJ_MENTION_CACHE, clear=True), patch.object(discovery, "_project_mention_cache_path", lambda _p: None):
			self.write("folder " + proj)
			self.assertTrue(discovery._file_mentions_project(self.path, proj))
			self.write("-other", "a")
			self.assertFalse(discovery._file_mentions_project(self.path, proj))
			self.write(" %s next" % proj, "a")
			self.assertTrue(discovery._file_mentions_project(self.path, proj))
			with patch("builtins.open", side_effect=AssertionError("read again")):
				self.assertTrue(discovery._file_mentions_project(self.path, proj))
			size, reads, real = os.path.getsize(self.path), [], open
			self.write(" more", "a")
			with patch("builtins.open", lambda *a, **k: reads.append(a[0]) or real(*a, **k)):
				self.assertTrue(discovery._file_mentions_project(self.path, proj))	# it only grew
			self.assertEqual(reads, [])
			self.write("y" * size)
			os.utime(self.path, (NOW, NOW))
			self.assertFalse(discovery._file_mentions_project(self.path, proj))

	def test_a_mention_in_another_case_on_windows(self):
		"""Windows names one folder in either case, so a mention counts in either; elsewhere it does not."""
		proj = os.path.abspath("/x/Proj")
		with patch.object(discovery, "_project_mention_cache_path", lambda _p: None):
			for windows in (True, False):
				with patch.dict(discovery._PROJ_MENTION_CACHE, clear=True), patch.object(discovery.PC, "is_windows", return_value=windows):
					self.write(proj.upper() + " ")
					self.assertEqual(discovery._file_mentions_project(self.path, proj), windows)

	def test_a_mention_at_the_end_of_the_part_read(self):
		"""A longer name that goes on behind the limit is another folder; a file that ends there counts until it grows."""
		proj = os.path.abspath("/x/proj")	# with a drive or a share on Windows, as a program writes it
		with patch.dict(discovery._PROJ_MENTION_CACHE, clear=True), patch.object(discovery, "_project_mention_cache_path", lambda _p: None):
			self.write(proj + "-two")
			self.assertFalse(discovery._file_mentions_project(self.path, proj, len(proj)))
			self.write(proj)
			self.assertTrue(discovery._file_mentions_project(self.path, proj, len(proj)))
			self.write("-two", "a")
			self.assertFalse(discovery._file_mentions_project(self.path, proj, len(proj)))

	def test_a_cache_file_that_changes_during_the_read(self):
		"""An answer is saved in the cache file of its own project, whatever another thread asks meanwhile."""
		one, two = (os.path.abspath("/x/" + name) for name in ("one", "two"))
		files = {name: os.path.join(os.path.dirname(self.path), name + ".json") for name in ("one", "two")}
		self.write(one + " ")
		real = discovery.once.stat

		def stat(path):
			"""Another thread asks for the other project now."""
			discovery._load_project_mention_cache(two)
			return real(path)
		with patch.multiple(discovery, _PROJ_MENTION_CACHE={}, _PROJ_MENTION_CACHE_FILE=None, _PROJ_MENTION_CACHE_DIRTY=False,
		                    _project_mention_cache_path=lambda project: files[os.path.basename(project)]), \
		     patch.object(discovery.once, "stat", stat):
			self.assertTrue(discovery._file_mentions_project(self.path, one))
			discovery._flush_project_mention_cache()
		self.assertFalse(os.path.exists(files["two"]))
		with open(files["one"], encoding="utf-8") as stream:
			self.assertEqual([row["match"] for row in json.load(stream).values()], [True])

	def test_the_working_folder(self):
		"""A rewrite of the same size counts, a longer file keeps its folder."""
		for name in ("red", "tan"):
			self.write(lines(dict(cwd="/x/" + name)))
			os.utime(self.path, (NOW, NOW + len(name) + (name == "tan")))
			self.assertEqual(discovery.transcript_cwd(self.path), "/x/" + name)
		self.write(lines(dict(cwd="/x/blue")), "a")
		self.assertEqual(discovery.transcript_cwd(self.path), "/x/tan")

	def test_two_cache_files(self):
		"""Entries go into the file of their project only, and those of the first are saved before the second is read."""
		folder = {name: os.path.abspath("/x/" + name) for name in ("one", "two")}
		caches = {name: os.path.join(self.dir, name + ".json") for name in ("one", "two")}
		self.write("[]", path=caches["two"])
		self.write("%s %s " % (folder["one"], folder["two"]))
		state = {"_PROJ_MENTION_CACHE": {}, "_PROJ_MENTION_CACHE_FILE": None, "_PROJ_MENTION_CACHE_DIRTY": False}
		with patch.multiple(discovery, **state), patch.object(discovery, "_project_mention_cache_path", lambda p: caches[os.path.basename(p)]):
			for name in ("one", "two"):
				self.assertTrue(discovery._file_mentions_project(self.path, folder[name]))
			discovery._flush_project_mention_cache()
		for name, path in caches.items():
			with open(path, encoding="utf-8") as f:
				self.assertEqual([key.split("|")[2] for key in json.load(f)], [folder[name]], name)

	def test_transcripts_are_listed_once(self):
		"""Several projects in one request share the list of files, not their answers."""
		folder = {name: os.path.abspath("/x/" + name) for name in ("one", "two")}
		for cid, project in (("aaaaaaaa", folder["one"]), ("bbbbbbbb", folder["two"])):
			path = os.path.join(self.dir, cid, ".system_generated", "logs", "transcript.jsonl")
			tkit.write(path, json.dumps({"cwd": project}) + "\n")
		glob, calls = GEMINI.discover.__func__.__globals__["glob"], []
		real = glob.glob
		with patch.dict(os.environ, ANTIGRAVITY_BRAIN_DIR=self.dir), patch.object(glob, "glob", lambda *a, **k: calls.append(a) or real(*a, **k)):
			for block, wanted in ((contextlib.nullcontext(), 2), (once.reads(), 1), (once.reads(), 1)):
				calls.clear()
				with block:
					found = [[s["sid"] for s in GEMINI.discover(p)] for p in folder.values()]
				self.assertEqual((found, len(calls)), ([["aaaaaaaa"], ["bbbbbbbb"]], wanted))

	def test_sessions_without_agents(self):
		"""Only a real folder of sub-agents is listed."""
		root = os.path.join(self.dir, "t")
		for name in ("none", "real", "file", "link"):
			os.makedirs(os.path.join(root, name))
		os.mkdir(os.path.join(root, "real", "subagents"))
		self.write("x", path=os.path.join(root, "file", "subagents"))
		with contextlib.suppress(OSError, NotImplementedError):	# Windows without the right to make links
			os.symlink(os.path.join(root, "real", "subagents"), os.path.join(root, "link", "subagents"))
		seen, real = [], CLAUDE._native_entries
		with patch.dict(os.environ, CLAUDE_TRANSCRIPTS_DIR=root), \
				patch.object(CLAUDE, "_native_entries", lambda folder, **k: seen.append(os.path.relpath(folder, root)) or real(folder, **k)):
			self.assertEqual(CLAUDE.native_agent_jobs(self.dir, NOW), [])
		self.assertEqual(seen, [".", os.path.join("real", "subagents")])


class Values(unittest.TestCase):
	"""Single values from texts and settings."""

	def test_limits_of_a_brief(self):
		"""Every named reason is read back, a default is not."""
		read = lambda why: limits.brief_context_limit("A\n   CONTEXT: 400,000 tokens (%s).\nB" % why)
		for why in ("review limit (set)", "review limit (config)", "largest window (review)", "manual override", "model maximum"):
			self.assertEqual(read(why), {"tokens": 400000, "reason": why})
		self.assertEqual((read("default"), read("review")), ({}, {}))

	def test_arguments_that_are_no_object(self):
		"""They count as none."""
		copilot = P.get_provider("copilot").PROTOCOLS[0]
		with patch.object(protocol, "detect_hook_protocol", return_value=copilot):
			for text, wanted in (("null", None), ("42", None), ("[1]", None), ('"x"', None), ("{", None), ('{"command": "ls"}', "ls")):
				_, data = protocol._normalize_hook_payload({"toolName": "bash", "toolArgs": text})
				self.assertEqual(data["tool_input"].get("command") or None, wanted, text)

	def test_numbers_of_settings(self):
		"""Infinity gives the default."""
		self.assertEqual([files.safe_int(v, 3) for v in (json.loads("1e999"), "1e999", "7.5", 7, None, True)], [3, 3, 7, 7, 3, 3])

	def test_a_setting_that_stands_there_twice(self):
		"""The one that counts is changed, and the reader sees the new value."""
		text = '{\n  "projects": {"a": 1},\n  "x": 2,\n  "projects": {"b": 1}, // last\n}\n'
		out = names._set_field(text, "projects", {"c": 1})
		self.assertEqual(config.json5_loads(out)["projects"], {"c": 1})
		self.assertIn('"projects": {"a": 1},\n  "x": 2,', out)
		self.assertIn("// last\n}\n", out)

	def test_prices_and_keys(self):
		"""The short ways give the answers of the long ones."""
		models = [m for key in limits.DEFAULT_PRICING for m in (key, key.upper(), key + "-9", key + " [fast]", "x/" + key)] + ["", None, "?", "own-1", "claude-3-", 5]
		for conf in (None, {}, {"own": {"input": 1}}, {"own": [1, 2, 3, 4], "claude": [0, 0, 0, 0]}, {"own": "bad"}):
			for model in models:
				self.assertEqual(limits._has_price(model, conf), limits.model_rates(model, conf) is not None, (model, conf))
		prefix = next(p.SESSION_KEY_PREFIX for p in P.providers() if p.SESSION_KEY_PREFIX)
		keys = ("s", prefix + "s", prefix + "x-s", "other-s", prefix, "", "x", "-s")
		self.assertEqual([k for k in keys if transcripts.is_session_key(k, "s")],
		                 [k for k in keys if k == "s" or k.startswith(prefix) and k.endswith("-s")])
		self.assertFalse(transcripts.is_session_key("s", ""))


if __name__ == "__main__":
	unittest.main()
