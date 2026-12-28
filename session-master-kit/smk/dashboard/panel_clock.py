"""Values of the tasks panel which move with the clock. They are left out of the panel's version, so that a panel whose other values are
unchanged is not sent again: the answer "unchanged" carries them alone and the page puts them into the rows it already has."""
from smk.dashboard import api_core

# Fields of a running task row; `view` holds the elapsed, remaining and percent texts.
ROW_FIELDS = ("elapsed_seconds", "progress_elapsed_seconds", "remaining_seconds", "eta_epoch", "eta_iso", "progress_pct", "view", "times")


def _ticks(row):
	"""Whether the clock moves the values of the task ROW."""
	return row.get("state") == "in_progress" or row.get("eta_epoch") is not None or bool(row.get("blocked_by_provider"))


def _rows(rows, clock):
	"""ROWS with the clock fields of the running ones moved into CLOCK."""
	out = []
	for row in rows:
		if _ticks(row):
			clock.setdefault("rows", {})[row["id"]] = {f: row[f] for f in ROW_FIELDS if f in row}
			row = {f: v for f, v in row.items() if f not in ROW_FIELDS}
		out.append(row)
	return out


def _loop(loop, clock):
	"""The task loop status without its ages and next dates, which go into CLOCK."""
	out = dict(loop)
	seen = loop.get("observed")
	if seen:
		clock["observed"] = seen
		out["observed"] = dict({f: seen.get(f) for f in ("state", "late", "stop_requested")}, delayed="delay" in seen)
	if loop.get("recurring"):
		clock["recurring"] = {r["id"]: {f: r.get(f) for f in ("next", "next_text")} for r in loop["recurring"]}
		out["recurring"] = [{f: v for f, v in r.items() if f not in ("next", "next_text")} for r in loop["recurring"]]
	return out


def _panel(data, clock):
	"""One set of tasks panel fields without the clock values."""
	out = dict(data)
	if "open" in out:
		out["open"] = _rows(out["open"], clock)
	if out.get("task_loop"):
		out["task_loop"] = _loop(out["task_loop"], clock)
	if out.get("verification"):
		clock["verified"] = out["verification"].get("last_verified")
		out["verification"] = dict(out["verification"], last_verified=clock["verified"] is not None)
	return out


def encode(name, data, known):
	"""(version, encoded body, fields of an "unchanged" answer) of the panel NAME. The tasks panel's version leaves the clock values
	out: elapsed times and next dates alone never send it again, and the body stays None when KNOWN is that version."""
	if name != "tasks":
		body = api_core.encode_json(data)
		return api_core.version_tag(body), body, {}
	stable, clock = split(data)
	version = api_core.version_of(stable)
	return version, None if known == version else api_core.encode_json(data), {"clock": clock} if clock else {}


def split(data):
	"""(DATA without the values that move with the clock, those values) of the tasks panel."""
	clock = {}
	stable = _panel(data, clock)
	if "by_project" in stable:	# each project's own fields, with their own clock values
		stable["by_project"], own = dict(stable["by_project"]), {}
		for key, fields in data["by_project"].items():
			found = {}
			stable["by_project"][key] = _panel(fields, found)
			if found:
				own[key] = found
		if own:
			clock["by_project"] = own
	return stable, clock
