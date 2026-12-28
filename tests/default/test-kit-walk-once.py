#!/usr/bin/env python3
"""One round of the index watcher reads each folder once and resolves its real path once, for every selection that walks it, and
finds the same files (stdlib only).
Usage: python3 -I tests/default/test-kit-walk-once.py [KIT_ROOT]"""
import collections
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
sys.dont_write_bytecode = True
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, tkit.kit_dir(root=ROOT))
from smk.search import catalog, data_index  # noqa: E402
try:
	from smk.search import walked
except ImportError:
	walked = None
sys.modules.setdefault("smk_platform_compat", SimpleNamespace(walk_needs_junction_check=lambda: False))
ok = tkit.ok

PROJECT = os.path.realpath(tkit.temp_dir("walk-once-"))
for rel in ("tools/a/x.py", "tools/a/y.sh", "tools/a/z.ps1", "tools/b/c/w.js", "tools/b/.hidden.py", "tools/.py", "docs/tools.md", "src/m.py"):
	os.makedirs(os.path.dirname(os.path.join(PROJECT, rel)), exist_ok=True)
	with open(os.path.join(PROJECT, rel), "w") as f:
		f.write('"""one"""\n')
try:
	os.symlink(os.path.join(PROJECT, "src"), os.path.join(PROJECT, "tools", "linked"))
	os.symlink(os.path.join(PROJECT, "src", "m.py"), os.path.join(PROJECT, "tools", "a", "link.py"))
	LINKS = True
except OSError:	# Windows without the right to make links
	LINKS = False
SELECTION = ({".py", ".sh"}, (), [])
FOLDERS = [os.path.join(PROJECT, *p) for p in (("tools",), ("tools", "a"), ("tools", "b"), ("tools", "b", "c"))]


def one_round():
	"""The walks of one round: the code index (twice, two selections), then the documentation catalog."""
	code = [list(data_index.walk_sources(PROJECT, ["."], SELECTION, set(), [])) for _ in range(2)]
	db = sqlite3.connect(":memory:")
	db.execute("create table meta(k text primary key, v text)")
	catalog.update(db, PROJECT, "p", catalog.settings({"catalog": True}, True), None, collections.Counter())
	rows = sorted(db.execute("select role, path from catalog_files"))
	db.close()
	return code, rows


expected = one_round()
reads, resolved = collections.Counter(), collections.Counter()
real_scandir, real_realpath = os.scandir, os.path.realpath


def scandir(path="."):
	reads[os.fspath(path).rstrip("/")] += 1
	return real_scandir(path)


def realpath(path, **more):
	resolved[os.fspath(path)] += 1
	return real_realpath(path, **more)


if walked:
	walked.begin()
with mock.patch.object(os, "scandir", scandir), mock.patch.object(os.path, "realpath", realpath):
	found = one_round()
if walked:
	walked.end()
ok(found == expected, "a round finds the same files", str((found, expected)))
ok(sorted(expected[0][0]) == ["src/m.py", "tools/a/x.py", "tools/a/y.sh", "tools/b/.hidden.py"], "a root `.` gives plain paths",
   str(expected[0][0]))
ok([p for r, p in expected[1] if r == "tools"] == ["tools/.py", "tools/a/x.py", "tools/a/y.sh", "tools/a/z.ps1", "tools/b/.hidden.py", "tools/b/c/w.js"],
   "the catalog finds the tools, not what links lead to", str(expected[1]))
counts = {os.path.relpath(f, PROJECT): reads[f] for f in FOLDERS}
WINDOWS = os.name == "nt"	# there the catalog matches by Path.glob and each real path is asked, because of junctions
ok(WINDOWS or set(counts.values()) == {1}, "each folder is read once", str(counts))
paths = {os.path.relpath(f, PROJECT): n for f, n in resolved.items() if f not in (PROJECT, PROJECT + "/.") and n > 1}
files = {rel: resolved[os.path.join(PROJECT, *rel.split("/"))] for rel in ("src/m.py", "tools/a/x.py")}
ok(WINDOWS or not paths and files == {"src/m.py": 0, "tools/a/x.py": 1}, "a real path is resolved once per folder, and of a file only when it is read",
   str((files, dict(resolved))))
if walked and LINKS:
	secret = os.path.join(os.path.realpath(tkit.temp_dir("walk-outside-")), "s.py")
	with open(secret, "w") as f:
		f.write("outside\n")
	inside = os.path.join(PROJECT, "tools", "a", "x.py")
	walked.begin()
	before = data_index.inside_source(PROJECT, "tools/a/x.py"), walked.lstat(inside)
	os.unlink(inside)
	os.symlink(secret, inside)
	got = data_index.read_source(PROJECT, "tools/a/x.py", 1000)
	walked.end()
	ok(before[0] == inside and got is None, "a link that takes the place of a seen file is not read", str(got))

watch = tkit.load_path("watch_walk_once", tkit.kit_path("index-watch", root=ROOT))
states = []
if walked:
	with mock.patch.object(watch, "SCRIPTS", ()), mock.patch.object(walked, "begin", lambda: states.append("begin")), \
			mock.patch.object(walked, "end", lambda: states.append("end")):
		watch.cmd_batch(SimpleNamespace(keys=["home"]))
ok(states == ["begin", "end"], "the batch child of the watcher shares the walk of a project", str(states))

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
