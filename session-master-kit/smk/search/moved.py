"""An index never answers for a folder it was not built from, and a folder that cannot be read never empties one.

Used by code_search and doc_search: require_readable() before every scan, rebuild() before a full scan and before a query."""
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from smk.base.errors import KitError
from smk.base import platform_compat as PC


def require_readable(root):
	"""Refuse to scan a folder that is missing or cannot be read: the scan would find nothing and drop every indexed file."""
	try:
		os.listdir(root)
		os.stat(os.path.join(root, "."))  # listing alone does not show that the files can be opened
	except OSError as e:
		raise KitError("project folder missing or unreadable, index kept: %s (%s)" % (root, e.strerror), code=2)


def stored(db):
	"""The meta table of the database DB, read without writing; {} when there is none."""
	if not os.path.isfile(db):
		return {}
	for mode in ("mode=ro", "immutable=1"):
		try:
			with closing(sqlite3.connect(Path(os.path.abspath(db)).as_uri() + "?" + mode, uri=True, timeout=5)) as c:
				return dict(c.execute("select k, v from meta"))
		except sqlite3.OperationalError:
			continue
		except sqlite3.Error:
			break
	return {}


# `pragma application_id` of the two indexes: the kit's mark
MARKS = {"code": 0x534D4B43, "doc": 0x534D4B44}
META = "create table if not exists meta(k text primary key, v text)"
SCHEMA = {"code": """
create table if not exists files(path text primary key, mtime real, kind text);
create table if not exists sym(id integer primary key, path text, module text, line int, kind text, name text, owner text, sig text, doc text);
create index if not exists sym_name on sym(name);
create index if not exists sym_lname on sym(lower(name));
create index if not exists sym_owner on sym(owner);
create index if not exists sym_path on sym(path);
create table if not exists cls(sym int, name text, path text, super text, ifaces text);
create index if not exists cls_name on cls(name);
create index if not exists cls_super on cls(super);
create table if not exists ref(kind text, name text, caller int, path text, line int);
create index if not exists ref_name on ref(name, kind);
create index if not exists ref_path on ref(path);
create index if not exists ref_caller on ref(caller);
""" + META + """;
create virtual table if not exists fts using fts5(name, owner, sig, doc, tokenize='unicode61');
create table if not exists dent(id integer primary key, path text, module text, line int, dkind text, ctype text, name text, owner text, sig text);
create index if not exists dent_lname on dent(lower(name));
create index if not exists dent_path on dent(path);
create virtual table if not exists dfts using fts5(name, owner, sig, text, tokenize='unicode61')""", "doc": """
create table if not exists files(path text primary key, mtime real, size int);
create table if not exists chunks(id integer primary key, path text, l1 int, l2 int, heading text, text text);
create index if not exists chunks_path on chunks(path);
create virtual table if not exists fts using fts5(heading, text, content='chunks', content_rowid='id', tokenize='porter unicode61')"""}
# without these an unmarked database is no index of an earlier kit
_BASE = {"code": {"files", "sym", "cls", "ref", "meta", "fts"}, "doc": {"files", "chunks", "fts"}}


def mark(c, kind):
	"""Mark the database of C as this kit's KIND index."""
	c.execute("pragma application_id=%d" % MARKS[kind])


def _statements(c):
	"""{name: statement} of everything in the database of C; the columns a later kit adds to `files` and `ref` are left out."""
	later = {"files": ", stamp text)", "ref": ", sites text)"}
	return {name: (sql or "").replace(later[name], ")") if name in later else sql
	        for name, sql in c.execute("select name, sql from sqlite_master") if not name.startswith("sqlite_stat")}


def owner_problem(c, kind):
	"""Why the database of the connection C is not this kit's KIND index; None when it has the kit's mark, is empty, or holds what a
	kit without the mark made: the same statements and nothing else. Reads only."""
	mark_now = c.execute("pragma application_id").fetchone()[0]
	if mark_now == MARKS[kind]:
		return None
	if mark_now:
		return "it is marked as another program's"
	have = _statements(c)
	if not have:
		return None
	from smk.search import catalog, data_index
	with closing(sqlite3.connect(":memory:")) as own:
		own.executescript(";".join((SCHEMA[kind], META, data_index.SOURCE_SCHEMA if kind == "code" else "", catalog.SCHEMA)))
		known = _statements(own)
	other = sorted(name for name, sql in have.items() if name not in known or known[name] != sql) or sorted(_BASE[kind] - set(have))
	return "not made by this kit: " + ", ".join(other[:5]) if other else None


def foreign(db, judge):
	"""JUDGE(connection) of the database DB, read without writing; None when there is none or it cannot be read."""
	if not os.path.isfile(db):
		return None
	try:
		with closing(sqlite3.connect(Path(os.path.abspath(db)).as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
			return judge(c)
	except sqlite3.Error:
		return None


def pin(projects, c):
	"""Start one read snapshot on the connection C, held until it closes, and refuse it when the index in that snapshot was built
	from another folder than the current project's."""
	c.execute("begin")
	try:
		meta = dict(c.execute("select k, v from meta"))
	except sqlite3.OperationalError as ex:
		if "no such table" in str(ex):  # never indexed
			return
		c.close()
		raise KitError("the index cannot say which folder it was built from (%s); nothing is answered from it" % ex, code=2)
	had = other_folder(meta, projects.folder(projects.current()))
	if had:
		c.close()
		raise KitError("the index was built from %s, not from the project's folder; nothing is answered from it, try again" % had, code=2)


def other_folder(meta, root):
	"""The folder the index was built from when that is not ROOT, else None."""
	had = meta.get("root")
	if had and os.path.normcase(os.path.realpath(had)) != os.path.normcase(os.path.realpath(root)):
		return had
	return None


def note(db, root):
	"""What `index-watch.py status` says about the folder of the index DB; "" when there is nothing to say."""
	meta = stored(db)
	had = other_folder(meta, root)
	if had:
		return "built from another folder (%s), not rebuilt yet: queries do not answer from it" % had
	if meta.get("moved_at"):
		return "rebuilt for this folder %s (was %s)" % (meta["moved_at"], meta.get("moved_from"))
	return ""


def rebuild(projects, current, db, build, refusal=None):
	"""Replace the index DB of a project whose key now points to another folder; returns False when there is nothing to do.

	PROJECTS is the registry this process started with, CURRENT() reads it again. BUILD(path) indexes the folder into the new
	database PATH. Until the new content is in place, and whenever it may not be built (REFUSAL), this raises: no old lines."""
	if not projects:
		return False
	key = projects.current()
	root = projects.folder(key)
	had = other_folder(stored(db), root)
	if not had:
		return False
	why = "the index %s was built from %s, project %s is now %s; nothing is answered from it" % (db, had, key, root)
	now = current()
	if not refusal and (not now or now.rows.get(key, {}).get("folder") != root):
		refusal = "the project configuration changed, restart this process"
	# a copy of a home that runs with the original's index folder must not replace the original's index
	if not refusal and key == "home" and os.path.isfile(os.path.join(had, "session-master-kit", "master.py")) \
			and all(other_folder({"root": had}, row["folder"]) for row in projects.rows.values()):
		refusal = "that folder is still a home of its own and not a registered project"
	if refusal:
		raise KitError("%s (%s; `index --project %s --force-root` replaces it)" % (why, refusal, key), code=2)
	try:
		with PC.state_files().locked(db, wait=0):
			if other_folder(stored(db), root):  # another process may have finished it
				_replace(db, had, build)
	except PC.state_files().LockTimeout:
		raise KitError("the index of project %s is being rebuilt for the new folder; nothing is answered until it is done, try again" % key, code=2)
	except (OSError, sqlite3.Error) as e:
		raise KitError("%s (rebuild failed: %s)" % (why, e), code=2)
	return True


def _remove(folder, prefix):
	"""Delete the files of FOLDER whose names start with PREFIX: a database with its side files."""
	for name in os.listdir(folder):
		if name.startswith(prefix):
			os.remove(os.path.join(folder, name))


def _replace(db, had, build):
	"""Build beside DB, then copy over it in one SQLite transaction (safe with open connections, unlike a file rename)."""
	folder, prefix = os.path.split(os.path.abspath(db))
	prefix += ".smk-build-"  # only the kit writes this name
	_remove(folder, prefix)  # a killed rebuild; the caller holds the lock of DB
	new = os.path.join(folder, prefix + os.urandom(8).hex())
	try:
		build(new)
		with closing(sqlite3.connect(new)) as src:
			src.executemany("insert or replace into meta values(?, ?)", [("moved_from", had), ("moved_at", time.strftime("%Y-%m-%d %H:%M"))])
			src.commit()
			with closing(sqlite3.connect(db, timeout=30)) as dst:
				src.backup(dst)
	finally:
		_remove(folder, os.path.basename(new))
