#!/usr/bin/env python3
"""Removed dashboard panels: they are gone from the page and the server, and a saved layout of an older version still loads.
Usage: python3 test-kit-dashboard-removed-panels.py KIT_PROJECT_ROOT"""
import importlib
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
ok = tkit.ok
GONE = ("task-groups", "agents", "efficiency", "activities", "refusals", "test-timings", "processes", "locks", "usage-history")


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(KIT, *parts), encoding="utf-8") as f:
		return f.read()


PAGE, APP = read("assets", "v2", "index.html"), read("assets", "v2", "app.js")
tkit.kit_loader(tkit.kit_path("kit_loader", folder=KIT)).install()
views = importlib.import_module("smk.dashboard.api_views")
snapshot = importlib.import_module("smk.dashboard.snapshot")

listed = re.findall(r"^  \{ id: '([\w-]+)', title: '([^']+)'", APP[APP.index("const PANELS = ["):APP.index("\n];", APP.index("const PANELS = ["))], re.M)
titles = dict(listed)
for pid in GONE:
	ok(pid not in titles and 'data-panel="%s"' % pid not in PAGE and pid not in views._VIEW_PANELS and pid not in snapshot.PANEL_WORK,
	   "panel %s is gone from the page and the server" % pid)
ok(titles.get("usage-recent") == "Token Usage" and [p for p in titles if p.startswith("usage")] == ["usage-recent"],
   "one token chart, called Token Usage", str(titles))
ok("14d" in views._USAGE_VIEW_OPTIONS["range"], "Token Usage still offers 14 days")

kept = {"range": "14d", "mode": "all", "height": "large"}
old = {"theme": "dark", "layout": {
	"order": ["locks", "usage-history", "usage-recent", "tasks", "efficiency"], "hidden": ["processes", "models"], "refresh": 30,
	"opts": dict({pid: {"height": "small"} for pid in GONE}, **{"usage-recent": kept, "usage-history": {"range": "14d"},
	             "activities": {"range": "7d", "model": "all"}, "efficiency": {"showDetails": False}, "processes": {"runningOnly": False}})}}
clean, dropped = views._clean_view(old)
ok(dropped == [], "a saved layout of an older version loads without a report", str(dropped))
ok(clean.get("layout") == {"order": ["usage-recent", "tasks"], "hidden": ["models"], "refresh": 30, "opts": {"usage-recent": kept}},
   "removed names are left out, Token Usage keeps its place and state", str(clean.get("layout")))
clean, dropped = views._clean_view({"layout": {"hidden": ["locks"], "order": ["usage-history"], "opts": {"locks": {"limit": 5}}}})
ok(dropped == [] and clean == {"layout": {"hidden": [], "order": [], "opts": {}}},
   "a layout of removed names only keeps its empty lists, so the default hidden list does not come back", str((clean, dropped)))
clean, dropped = views._clean_view({"layout": {"hidden": ["no-such-panel", "tasks"]}})
ok(dropped == ["/layout/hidden/0"], "an unknown name is still reported", str(dropped))
reads = importlib.import_module("smk.dashboard.api_reads")
answer = reads.get_panels({}, {"ids": [",".join(p for p in GONE if p != "usage-history")]})
ok(answer.get("panels") == {}, "a page of an older version which still asks for removed panels gets no error entries", str(answer.get("panels")))
for body, pointer in (({"layout": {"agents": True}}, "/layout/agents"), ({"layout": {"opts": {"tasks": {"locks": 3}}}}, "/layout/opts/tasks/locks"),
                      ({"agents": True}, "/agents")):
	try:
		views.patch_view_settings(None, body)	# refused before the saved view is touched
		refused = None
	except views.api_core.ApiError as ex:
		refused = ex.status
	clean, dropped = views._clean_view(body)
	ok(refused == 400 and clean == {} and pointer in dropped, "a removed name in another place is invalid: %s" % pointer, str((refused, clean, dropped)))
clean, dropped = views._clean_view({"layout": {"refresh": 30, "agents": True, "opts": {"locks": {}, "tasks": {"locks": 3, "group": "all"}}}})
ok(clean == {"layout": {"refresh": 30, "opts": {"tasks": {"group": "all"}}}} and sorted(dropped) == ["/layout/agents", "/layout/opts/tasks/locks"],
   "a mixed patch keeps its valid part and reports the removed names in other places", str((clean, dropped)))


def holes(shown):
	"""Columns of the two-column grid with an empty stretch between panels, when the panels SHOWN are shown besides the default ones."""
	used, found = [set(), set()], []
	block = APP[APP.index("const PANELS = ["):APP.index("\n];", APP.index("const PANELS = ["))]
	for line in block.split("\n")[1:]:
		pid = re.search(r"id: '([\w-]+)'", line)
		if not pid or "optin: true" in line or ("hidden: true" in line and pid[1] not in shown):
			continue
		height = re.search(r"height: '(\w+)'", line)
		rows, cols, at = {"small": 3, "medium": 6, "large": 9}[height[1] if height else "medium"], 2 if "wide: true" in line else 1, None
		row = 0
		while at is None:	# dense flow: the first free place from the top, left to right
			for col in range(3 - cols):
				if at is None and all(r not in used[c] for c in range(col, col + cols) for r in range(row, row + rows)):
					at = col
					for c in range(col, col + cols):
						used[c].update(range(row, row + rows))
			row += 1
	for column, taken in enumerate(used):
		if len(taken) != max(taken) + 1:
			found.append(column)
	return found


for shown in ((), ("notes",), ("models",), ("notes", "models")):
	ok(holes(shown) == [], "no empty stretch in the two-column grid with %s shown" % (" and ".join(shown) or "the default panels"), str(holes(shown)))
retired = re.search(r"const RETIRED_PANELS = \[([^\]]*)\];", APP)
ok(bool(retired) and set(re.findall(r"'([\w-]+)'", retired[1])) == set(GONE),
   "the page knows the removed names")
print("removed panels: %s" % ("OK" if not tkit.failures() else "%d FAIL" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
