"""A ledger database that another connection keeps locked: a transaction that rolls back, and a write refused in one line. What tells a
locked or unreadable database from a damaged one."""
from contextlib import closing, contextmanager
import json
import os
import sqlite3

from smk.base.errors import KitError


def is_busy(ex):
	"""True for a database that another connection kept locked for the whole busy timeout."""
	return (getattr(ex, "sqlite_errorcode", None) or 0) & 255 == sqlite3.SQLITE_BUSY


def is_damage(ex):
	"""True for an error by which SQLite says that the file is damaged or no database."""
	return (getattr(ex, "sqlite_errorcode", None) or 0) & 255 in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def is_damaged(db):
	"""True when SQLite proves the file DB damaged: it is no database, or the integrity check finds a fault. False when it is sound, and
	when it is locked or cannot be read: that says nothing about its content."""
	try:
		with closing(sqlite3.connect(db)) as con:
			return con.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok"
	except sqlite3.Error as ex:
		return is_damage(ex)


@contextmanager
def transaction(con, lock="IMMEDIATE", undo=None):
	"""BEGIN LOCK ... COMMIT; any error, also of the COMMIT, rolls back. UNDO(error) takes back what the caller wrote beside the database:
	before the ROLLBACK, while LOCK still keeps readers out, and never once the COMMIT went through."""
	con.execute("BEGIN " + lock)
	try:
		yield con
		con.execute("COMMIT")
	except BaseException as ex:
		try:
			if undo and (con.in_transaction or isinstance(ex, sqlite3.Error)):	# neither: an interrupt just after the COMMIT
				undo(ex)
		finally:
			if con.in_transaction:
				con.execute("ROLLBACK")
		raise


def _left(path, size):
	"""What a write that could not be cut back means for the change: the ledger PATH holds its whole line behind SIZE, or a part of it."""
	try:
		with open(path, "rb") as f:
			f.seek(size)
			whole = isinstance(json.loads(f.read()), dict)
	except ValueError:	# a part of the line: the next writer moves it aside
		whole = False
	except OSError:
		return "it cannot be read now: look whether the change was saved before you repeat the command."
	if whole:
		return "the change is in that file and the next write takes it into the database; do not repeat the command."
	return "only a part of the change is there, which counts for nothing: nothing was saved, run the command again."


def cut_back(path, size, db, ex):
	"""The write of a line into the ledger PATH failed with EX: PATH gets its length SIZE from before it again. KitError when it cannot."""
	try:
		if os.path.getsize(path) > size:
			os.truncate(path, size)
	except FileNotFoundError:
		pass	# a new ledger whose first line never got a file
	except OSError as failed:
		raise KitError("Ledger database: %s %s and %s could not be cut back (%s): %s"
		               % (db, "stayed busy" if is_busy(ex) else "failed (%s)" % ex, path, failed, _left(path, size))) from ex


@contextmanager
def refusal(db, seconds, outcome="nothing was saved, run the command again"):
	"""Around one write of the ledger, under the ledger lock: an error of the database DB (busy for SECONDS, full disk, damage) becomes a
	KitError. OUTCOME ends the message."""
	try:
		yield
	except sqlite3.DatabaseError as ex:
		if is_busy(ex):
			raise KitError("Ledger database: %s stayed busy for %g s; %s." % (db, seconds, outcome)) from ex
		if is_damage(ex):
			raise KitError("Ledger database: %s is damaged (%s); %s. Delete that file: the next command rebuilds it from the text ledger "
			               "(the file claims are lost)." % (db, ex, outcome)) from ex
		raise KitError("Ledger database: %s cannot be written (%s); %s." % (db, ex, outcome)) from ex
