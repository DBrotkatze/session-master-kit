"""Paths of the SQLite query log and the databases used by the kit."""
import glob
import os

from smk.base.errors import KitError
from smk.dashboard import shared


def _sqlite_metrics_path():
	"""Path of the SQLite query-metrics JSONL in the state folder."""
	return os.path.join(shared.M.STATE, "sqlite-metrics.jsonl")


def _own_databases():
	"""(path, label) of the databases the kit opens beside the indexes, caches and the ledger: the machine metrics of the queue
	service and the query databases."""
	found = []
	try:
		from smk.jobqueue import store as queue	# on use: it imports the session's home, which the dashboard may not have
		found.append((queue.metrics_path(), "Machine metrics"))
	except (ImportError, KitError, OSError):
		pass
	top = glob.escape(os.path.join(shared.M.STATE, "query"))
	for pattern in ("all.sqlite", "project-*.sqlite"):
		found.extend((path, "Record queries") for path in glob.glob(os.path.join(top, "*", pattern)))
	return found
