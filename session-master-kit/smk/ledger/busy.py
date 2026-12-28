"""A ledger database that another connection keeps locked: a transaction that rolls back, and a write refused in one line. What tells a
locked or unreadable database from a damaged one."""
from contextlib import closing, contextmanager
import os
import sqlite3
from types import SimpleNamespace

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
def transaction(con, lock="IMMEDIATE"):
	"""BEGIN LOCK ... COMMIT; any error, also of the COMMIT, rolls back."""
	con.execute("BEGIN " + lock)
	try:
		yield con
		con.execute("COMMIT")
	except BaseException:
		if con.in_transaction:
			con.execute("ROLLBACK")
		raise


@contextmanager
def refusal(path, db, seconds, outcome="nothing was saved, run the command again"):
	"""Around one write of the ledger PATH, under the ledger lock: an error of the database DB (busy for SECONDS, full disk, damage)
	becomes a KitError.
	OUTCOME ends the message. A caller that has appended a line sets `size`, the length of PATH before it; PATH is then cut back to it."""
	write = SimpleNamespace(size=None)
	try:
		yield write
	except sqlite3.DatabaseError as ex:
		if write.size is not None:
			try:
				os.truncate(path, write.size)
			except OSError as failed:
				raise KitError("Ledger database: %s %s and %s could not be cut back (%s): the change is in that file and "
				               "the next write takes it into the database; do not repeat the command."
				               % (db, "stayed busy" if is_busy(ex) else "failed (%s)" % ex, path, failed)) from ex
		if is_busy(ex):
			raise KitError("Ledger database: %s stayed busy for %g s; %s." % (db, seconds, outcome)) from ex
		if is_damage(ex):
			raise KitError("Ledger database: %s is damaged (%s); %s. Delete that file: the next command rebuilds it from the text ledger "
			               "(the file claims are lost)." % (db, ex, outcome)) from ex
		raise KitError("Ledger database: %s cannot be written (%s); %s." % (db, ex, outcome)) from ex
