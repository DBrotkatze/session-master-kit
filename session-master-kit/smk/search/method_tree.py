"""`tree NAME`: who calls a method, who calls those, and so on; with --down what it calls.

The tree is searched breadth first, so the line budget goes to the nearest calls and every definition is opened where it is nearest
to the root; it is printed depth first. A call is followed when its receiver names the class, or when no other definition of the name is
known. An ambiguous call is shown with a mark and not followed.

  Owner.name  path:line,line  marks  [notes]      `:line` alone is the file of the line above; `?` = receiver not known, after a
                                                  line number: only there
"""
import argparse
import re
from collections import deque

from smk.search import calls as call_index
from smk.search.calls import OTHER, RIGHT, UNSURE, Calls, label

# a folder of tests, a file `test_x.py`, `x_test.go` or `x.spec.ts`; and in the way of a class name `XTest.java`, `XIT.java` or `TestX.java`
TEST = re.compile(r"(?i:(?:^|/)(?:tests?|it|test[-_][^/]*|[^/]+[-_]tests?)(?:/|$)|(?:^|/)test[_-][^/]*$|(?:^|[/_.-])(?:tests?|spec)\.\w+$)"
                  r"|(?:Tests?|(?<![A-Z])IT|Spec)\.\w+$|(?:^|/)Tests?[A-Z]\w*\.\w+$")
MAX_DEPTH, MAX_BRANCHES, MAX_LINES = 8, 40, 200
CODE, TESTS, UNCERTAIN = range(3)	# each with a quota of its own below one method, the uncertain ones a small one
SITES = 4	# line numbers shown for one caller


def bounded(maximum):
	"""An argparse type: a whole number from 1 to MAXIMUM."""
	def parse(value):
		if not re.fullmatch("[0-9]{1,4}", value) or not 1 <= int(value) <= maximum:
			raise argparse.ArgumentTypeError(f"expected a number from 1 to {maximum}")
		return int(value)
	return parse


def add(parsers):
	"""Register the subcommand."""
	p = parsers.add_parser("tree", help="callers (or with --down the called methods) over several levels")
	p.add_argument("name", help="method, Owner.method or class")
	p.add_argument("--down", action="store_true", help="what the method calls, instead of who calls it")
	p.add_argument("--depth", "-d", type=bounded(MAX_DEPTH), default=3, help=f"levels (default 3, at most {MAX_DEPTH})")
	p.add_argument("--branches", "-b", type=bounded(MAX_BRANCHES), default=5, help="entries shown below one method, tests counted separately (default 5)")
	p.add_argument("--lines", "-n", type=bounded(MAX_LINES), default=40, help=f"lines of the whole tree (default 40, at most {MAX_LINES})")
	p.add_argument("--module", help="only definitions in files below this path are the root")
	p.set_defaults(f=tree)


class Node:
	"""One printed line: a definition or a name, where it is called, and what is below it."""

	def __init__(self, home, name, path, lines, marks="", above=None, opens=False):
		self.home, self.name, self.path, self.lines, self.marks = home, name, path, lines, marks
		self.above, self.opens, self.notes, self.below = above, opens, [], []

	def nodes(self, level=0):
		"""(node, level) of this node and of everything below it, in the order of printing."""
		yield self, level
		for node in self.below:
			yield from node.nodes(level + 1)


def text(root):
	"""The lines of the tree below ROOT."""
	out, path = [], ""
	for node, level in root.nodes():
		where = f"  {'' if node.path == path else node.path}:{node.lines}" if node.path else ""
		out.append("  " * level + node.name + where + node.marks + (f"  [{', '.join(node.notes)}]" if node.notes else ""))
		path = node.path or path
	return out


def _key(home):
	return home and (home.path, home.owner, home.name)


def _numbers(places):
	"""`line,line` of the PLACES [(place, whether its receiver is known)] in one file; when only some are known, `line?` for the others."""
	lines = {}
	for place, sure in places:
		lines[place.line] = lines.get(place.line, True) and sure
	mixed = any(sure for _, sure in places)
	numbers = [f"{line}{'' if sure or not mixed else '?'}" for line, sure in sorted(lines.items())]
	return ",".join(numbers[:SITES]) + ("..." if len(numbers) > SITES else "")


def _marks(places):
	kinds = {place.kind for place, _ in places}
	return ("" if any(sure for _, sure in places) else "  ?") + ("  (new)" if kinds == {"new"} else "  (::)" if kinds == {"mref"} else "")


def callers_below(calls, home):
	"""([(caller, its places as [(place, certain)], verdict, whether to follow it)] with the certain ones first, number of calls of the
	same name on other classes)."""
	groups, other = {}, 0
	target = home
	if home.kind == "ctor":	# called by the name of its class
		target = next((h for h in calls.homes(home.owner) if h.path == home.path), home)
	for place in calls.places(target.name):
		found = calls.judge(target, place)
		if not found:
			continue
		if found[0] == OTHER:
			other += 1
			continue
		groups.setdefault(_key(place.caller) or (place.path,), []).append((place, found[0] == RIGHT))
	out = []
	for places in groups.values():
		verdict = RIGHT if any(sure for _, sure in places) else UNSURE
		out.append((places[0][0].caller, places, verdict, verdict == RIGHT or calls.unmistakable(target)))
	return sorted(out, key=lambda row: row[2]), other


def _caller_nodes(calls, node):
	"""The callers of NODE as new nodes, and the note about calls of other classes."""
	found, other = callers_below(calls, node.home)
	nodes = []
	for caller, places, _, follow in found:
		path = places[0][0].path
		child = Node(caller, label(caller) if caller else "(top level)", path, _numbers(places), _marks(places), node, follow and bool(caller))
		if not follow:
			child.notes.append("not followed")
		nodes.append((UNCERTAIN if not follow else TESTS if TEST.search(path) else CODE, child))
	return nodes, [f"{other} of other classes"] if other else []


def _called_nodes(calls, node):
	"""The methods that NODE calls as new nodes, and the note about names outside the index."""
	groups, outside = {}, {}
	for name, place in calls.called_from(node.home.ids):
		if place.receiver == "+":
			continue
		homes, sure = calls.resolve(name, place)
		if not homes:
			outside[name] = None
			continue
		group = groups.setdefault((name, *(_key(home) for home in homes[:9])), (homes, []))
		group[1].append((place, sure))
	nodes = []
	for (name, *_), (homes, places) in groups.items():
		home = homes[0] if len(homes) == 1 and (any(sure for _, sure in places) or calls.unmistakable(homes[0])) else None
		child = Node(home, label(home) if home else name, home.path if home else "", home.line if home else 0,
		             f"  from line {_numbers(places)}" + _marks(places), node, bool(home))
		if not home:
			child.notes.append(f"{len(homes)} definition{'s' * (len(homes) > 1)}, not followed")
		nodes.append((UNCERTAIN if not home else TESTS if TEST.search(home.path) else CODE, child))
	names = list(outside)
	return nodes, ["outside the index: " + " ".join(names[:6]) + (f" +{len(names) - 6}" if len(names) > 6 else "")] if names else []


def grow(calls, roots, a):
	"""Fill the nodes ROOTS breadth first within the limits of the arguments A; True when the line limit stopped it."""
	below = _called_nodes if a.down else _caller_nodes
	expanded, used = {_key(root.home) for root in roots}, len(roots)
	todo = deque((root, 0) for root in roots)
	while todo:
		node, level = todo.popleft()
		if level >= a.depth or not node.opens:
			continue
		found, notes = below(calls, node)
		shown, left = [0, 0, 0], [0, 0, 0]
		for group, child in found:
			if shown[group] >= (a.branches if group != UNCERTAIN or not level else min(a.branches, 2)):
				left[group] += 1
				continue
			if used >= a.lines:
				node.notes.append("more below, line limit")
				return True
			shown[group] += 1
			used += 1
			node.below.append(child)
			key = _key(child.home)
			if child.opens and key in expanded:
				above = node
				while above and _key(above.home) != key:
					above = above.above
				child.notes.append("recursion" if above else "shown elsewhere")
				child.opens = False
			elif child.opens:
				expanded.add(key)
				todo.append((child, level + 1))
		node.notes += [f"+{count} {what}" for count, what in zip(left, ("more", "more in tests", "more uncertain")) if count] + notes
	return False


def tree(a, c):
	"""Print the tree of one name; returns the number of its lines."""
	calls = Calls(c)
	homes = call_index.find_homes(calls, a.name, a.module)
	if not homes:
		print("no such method or class")
		return 0
	what = "calls" if a.down else "callers"
	if len(homes) > 1:
		print(f"{len(homes)} definitions of {a.name}. Name one: tree Owner.name, or --module PATH")
		for home in homes[:a.lines]:
			print(f"  {label(home)}  {home.path}:{home.line}")
		if len(homes) > a.lines:
			print(f"... {len(homes) - a.lines} more")
		return min(len(homes), a.lines)
	home = homes[0]
	more = len(home.ids) - 1 if home.kind != "class" else 0
	root = Node(home, label(home), home.path, home.line, (f"  (+{more} overloads)" if more else "") + f"  {what}, {a.depth} levels", None, True)
	stopped = grow(calls, [root], a)
	out = text(root)
	print("\n".join(out))
	if not root.below and not stopped:
		print("none found by name")
	if stopped:
		print(f"stopped at {a.lines} lines (--lines, --branches, --depth)")
	return len(out)
