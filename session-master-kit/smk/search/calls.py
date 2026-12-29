"""Who calls what in the code index: by name alone, and by the class a call belongs to.

The readers note for every call what its receiver can be (readers.base.Site); Calls compares that with the class hierarchy. The answer
is one of three: the call belongs to the asked definition, it may, or it names another class. Nothing is left out of an answer."""
import os
import sqlite3
from collections import namedtuple

from smk.readers.base import module_path, unpack_sites

CALLABLE = ("function", "method", "ctor", "class")
_MARKS = ",".join("'%s'" % kind for kind in CALLABLE)
CALLED = ("(r.kind in ('call','new','mref') or (r.kind='callx' and exists (select 1 from sym d where d.name=r.name "
          "and d.kind in (" + _MARKS + "))))")
RIGHT, UNSURE, OTHER = range(3)
TOGETHER = ((".java", ".kt", ".kts", ".scala", ".groovy", ".gradle"), (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".vue", ".html"),
            (".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"))
KIND_NOTES = {"new": "  (new)", "mref": "  (::)"}

# A definition: all overloads of one name in one class of one file, or a class with its constructors
Home = namedtuple("Home", "path line kind owner name ids")
# A place of a call; caller is a Home without ids, or None outside every definition
Place = namedtuple("Place", "path line kind receiver caller")


def limited(lines, n):
	"""Print the first N lines and a note with the number of lines left out."""
	for line in lines[:n]:
		print(line)
	if len(lines) > n:
		print(f"... {len(lines)-n} more (raise -n)")


def in_module(path, module):
	"""True when the file PATH is the module `folder/name`, given from any folder above it, or `/folder/name` from the top folder."""
	stem = os.path.splitext(path)[0]
	stem = stem[:-len("/__init__")] if stem.endswith("/__init__") else stem
	if module.startswith("/"):
		return stem == module[1:]
	return bool(module) and (stem == module or stem.endswith("/" + module))


def language(path):
	"""The languages whose code can call each other directly, by the ending of PATH."""
	ending = os.path.splitext(path)[1].lower()
	return next((group[0] for group in TOGETHER if ending in group), ending)


def label(home):
	"""`Owner.name` of a definition."""
	return f"{home.owner}.{home.name}" if home.owner else home.name


class Calls:
	"""Definitions, call places and class hierarchy of the index C, each read once."""

	def __init__(self, c):
		self.c, self._parents, self._above, self._homes, self._places, self._files, self._unmistakable, self._holders = c, {}, {}, {}, {}, {}, {}, {}
		try:
			c.execute("select sites from ref limit 0")
			self.column = "r.sites"
		except sqlite3.OperationalError:	# an index of an earlier kit that cannot be written
			self.column = "null"

	def parents(self, name):
		"""(names of the direct supertypes of the class NAME, whether the index has that class)."""
		if name not in self._parents:
			rows = self.c.execute("select super, ifaces from cls where name=?", (name,)).fetchall()
			self._parents[name] = list(dict.fromkeys(n for row in rows for n in (row[0], *(row[1] or "").split(",")) if n)), bool(rows)
		return self._parents[name]

	def above(self, name):
		"""(NAME and its supertypes, the nearest first; whether one of the supertypes is not in the index)."""
		if name not in self._above:
			order, outside = {name: None}, False
			for one in order_grows(order):
				parents, _ = self.parents(one)
				order.update(dict.fromkeys(parents))
			outside = any(not self.parents(one)[1] for one in order if one != name)
			self._above[name] = order, outside
		return self._above[name]

	def homes(self, name):
		"""The definitions of NAME that can be called; the constructors of a class belong to the class."""
		if name not in self._homes:
			found = {}
			for key, path, line, kind, owner in self.c.execute(
					f"select id,path,line,kind,owner from sym where name=? and kind in ({_MARKS}) order by path,line,id", (name,)).fetchall():
				group = found.setdefault((path, owner), [line, kind, []])
				group[2].append(key)
			homes = [Home(path, line, kind, owner, name, tuple(ids)) for (path, owner), (line, kind, ids) in found.items()]
			classes = {h.path for h in homes if h.kind == "class"}
			homes = [h for h in homes if not (h.kind == "ctor" and h.owner == name and h.path in classes)]
			self._homes[name] = [h._replace(ids=h.ids + self._constructors(h)) if h.kind == "class" else h for h in homes]
		return self._homes[name]

	def _constructors(self, home):
		return tuple(key for key, in self.c.execute("select id from sym where path=? and owner=? and kind='ctor'", (home.path, home.name)))

	def places(self, name):
		"""Every place where NAME is called, constructed or referred to with `::`, in the order of files and lines."""
		if name not in self._places:
			rows = self.c.execute(f"select r.path,r.line,r.kind,r.caller,{self.column},s.path,s.line,s.kind,s.owner,s.name from ref r "
			                      f"left join sym s on s.id=r.caller where r.name=? and {CALLED} order by r.path,r.line,r.rowid", (name,)).fetchall()
			self._places[name] = _unpack(rows)
		return self._places[name]

	def called_from(self, ids):
		"""[(name, Place)] of the calls inside the definitions IDS, in the order of lines."""
		marks = ",".join("?" * len(ids))
		rows = self.c.execute(f"select r.path,r.line,r.kind,r.caller,{self.column},null,null,null,null,r.name from ref r "
		                      f"where r.caller in ({marks}) and {CALLED} order by r.line,r.rowid", ids).fetchall()
		by_name = {}
		for row in rows:
			by_name.setdefault(row[9], []).append(row)
		out = [(name, place) for name, group in by_name.items() for place in _unpack(group)]
		return sorted(out, key=lambda found: found[1].line)

	def free(self, home):
		"""True when a call without receiver in its file can mean HOME: a class or a function that is no member of a class."""
		if home.kind == "class" or not home.owner:
			return True
		if home.kind != "function":
			return False
		if home.path not in self._holders:	# the owner of a nested function is the function around it
			self._holders[home.path] = {name for name, in self.c.execute(
				"select name from sym where path=? and kind not in ('function','method','ctor','field')", (home.path,))}
		return home.owner not in self._holders[home.path]

	def judge(self, home, place):
		"""(RIGHT, UNSURE or OTHER, the class of the receiver) of a PLACE that calls the name of HOME; None: it is listed as a construction."""
		if place.receiver == "+":
			return None
		if home.path and language(place.path) != language(home.path):
			return OTHER, ""
		types = {home.name} if home.kind == "class" else {home.owner} - {""}
		verdict, shown = OTHER, ""
		for item in place.receiver.split(","):
			found, kind = OTHER, ""
			if item == "?":
				found = UNSURE
			elif item == "=":
				found = RIGHT if place.path == home.path and self.free(home) else OTHER
			elif item.startswith("@"):
				module = module_path(item)
				if home.path and (home.kind == "class" or not home.owner) and in_module(home.path, module):
					found = RIGHT
				elif not any(in_module(h.path, module) for h in self.homes(home.name)):
					found = UNSURE	# passed on by another module, or a method of an object of that module
			else:
				kind = item.lstrip("^")
				found = min((self._relation(kind, item[0] == "^", one, home, place) for one in types), default=OTHER)
			if found < verdict or not shown:
				shown = kind or shown
			verdict = min(verdict, found)
			if verdict == RIGHT:
				break
		return verdict, shown

	def _class_files(self, name):
		"""The files that declare a class NAME."""
		if name not in self._files:
			self._files[name] = {path for path, in self.c.execute("select path from sym where name=? and kind='class'", (name,))}
		return self._files[name]

	def _relation(self, kind, upwards, owner, home, place):
		"""How a receiver of the class KIND relates to the member of HOME in the class OWNER. UPWARDS: called through `super`."""
		if kind == owner:
			paths = self._class_files(owner)
			if len(paths) > 1 and home.path in paths and place.path != home.path:	# classes of the same name
				same_folder = os.path.dirname(place.path) == os.path.dirname(home.path)
				return RIGHT if same_folder else UNSURE
			return RIGHT
		if home.kind == "class":
			return OTHER
		above, _ = self.above(kind)
		if owner in above:	# inherited, unless a class between them has its own
			between = set(above) - set(self.above(owner)[0])
			return UNSURE if any(h.owner in between for h in self.homes(home.name)) else RIGHT
		mine, outside = self.above(owner)
		if kind in mine:
			return OTHER if upwards else RIGHT
		return UNSURE if kind == "Object" or outside and not self.parents(kind)[1] else OTHER

	def unmistakable(self, home):
		"""True when a call of the name of HOME with an unknown receiver can be followed: no other definition of the name in that
		language, and no call that names a class outside the index (a name like `update` or `close`)."""
		if home not in self._unmistakable:
			same = [h for h in self.homes(home.name) if language(h.path) == language(home.path)]
			self._unmistakable[home] = len(same) == 1 and not any(
				(self.judge(home, place) or (RIGHT,))[0] == OTHER for place in self.places(home.name) if language(place.path) == language(home.path))
		return self._unmistakable[home]

	def resolve(self, name, place):
		"""(definitions a call of NAME at PLACE goes to, whether its receiver says so); an empty list: outside the index."""
		homes = [h for h in self.homes(name) if language(h.path) == language(place.path)]
		unsure = False
		for item in place.receiver.split(","):
			found = []
			if item == "?":
				unsure = True
			elif item == "=":
				found = [h for h in homes if h.path == place.path and self.free(h)]
			elif item.startswith("@"):
				module = module_path(item)
				found = [h for h in homes if in_module(h.path, module) and (not h.owner or h.kind == "class")]
				unsure = unsure or not found
			elif item != "+":
				kind = item.lstrip("^")
				owned = {}
				for h in homes:
					owned.setdefault(h.name if h.kind == "class" else h.owner, []).append(h)
				above, outside = self.above(kind)
				found = next((owned[one] for one in above if one in owned), [])
				found = found or [h for one, group in owned.items() if one and item[0] != "^" and kind in self.above(one)[0] for h in group]
				found = [h for h in found if h.path == place.path] or found
				unsure = unsure or not found and kind == "Object"
			if found:
				return found, True
		return (homes, False) if unsure else ([], False)


def order_grows(order):
	"""Iterate over the keys of the dictionary ORDER while it grows."""
	at = 0
	while at < len(order):
		yield list(order)[at]
		at += 1


def _unpack(rows):
	"""Places of the reference ROWS of one name: a row with sites stands for all places of its caller and kind. Sites that cannot be
	read are as none: the receiver is not known."""
	read = [unpack_sites(row[4]) if row[4] else None for row in rows]
	packed = {(row[0], row[3], row[2]) for row, sites in zip(rows, read) if sites}
	out = {}
	for (path, line, kind, key, _, home_path, home_line, home_kind, owner, name), sites in zip(rows, read):
		caller = Home(home_path, home_line, home_kind, owner, name, (key,)) if home_path else None
		if sites:
			for number, receiver in sites:
				out[Place(path, number, kind, receiver, caller)] = None
		elif (path, key, kind) not in packed:
			out[Place(path, line, kind, "?", caller)] = None
	return sorted(out, key=lambda p: (p.path, p.line))


def find_homes(calls, symbol, module=""):
	"""The definitions meant by `name`, `Owner.name` or `module.name` in files below MODULE."""
	owner, _, name = symbol.rpartition(".")
	owner = owner.rpartition(".")[2]
	homes = [h for h in calls.homes(name) if h.path.startswith(module or "")]
	if not owner:
		return homes
	return ([h for h in homes if h.owner == owner] or [h for h in homes if h.kind == "class" and owner == name]	# `Name.Name`: its constructor
	        or [h for h in homes if not h.owner and in_module(h.path, owner)])


def callers_of_member(a, c):
	"""`callers Owner.name`: the calls that belong to that class first, below them the uncertain ones and those of other classes."""
	calls = Calls(c)
	owner, _, name = a.name.rpartition(".")
	homes = find_homes(calls, a.name) or [Home("", 0, "method", owner.rpartition(".")[2], name, ())]
	if homes[0].kind == "ctor":	# a constructor is called by the name of its class
		homes = [h for h in calls.homes(homes[0].owner) if h.path in {one.path for one in homes}] or homes
	groups = [], [], []
	for place in calls.places(homes[0].name):
		if a.module and not place.path.startswith(a.module):
			continue
		found = [one for one in (calls.judge(home, place) for home in homes) if one]
		if not found:
			continue
		verdict, kind = min(found)
		who = label(place.caller) if place.caller else "-"
		note = f"  (on {kind})" if kind and kind != homes[0].owner and kind != homes[0].name else ""
		groups[verdict].append(f"{place.path}:{place.line}  in {who}{KIND_NOTES.get(place.kind, '')}{note}")
	groups = [list(dict.fromkeys(group)) for group in groups]
	total = sum(map(len, groups))
	print(f"{total} call sites of {a.name}(): {len(groups[RIGHT])} of this class, {len(groups[UNSURE])} uncertain, {len(groups[OTHER])} of other classes")
	limited(groups[RIGHT], a.n)
	for verdict, title in ((UNSURE, "uncertain: receiver not known from its file"), (OTHER, "other classes")):
		if groups[verdict]:
			print(f"-- {title} ({len(groups[verdict])}) --")
			limited(groups[verdict], a.n)
	return total


def callers(a, c):
	"""`callers NAME`: print the methods that call NAME (by name) with the file and line of the call. `Owner.NAME`: by class."""
	if "." in a.name.strip("."):
		return callers_of_member(a, c)
	rs = c.execute(f"select r.path,r.line,r.kind,s.owner,s.name from ref r left join sym s on s.id=r.caller where r.name=? and {CALLED} "
	               "order by r.path, r.line", (a.name,)).fetchall()
	out = [f"{path}:{line}  in " + (f"{owner}.{name}" if owner else name or "-") + KIND_NOTES.get(kind, "")
	       for path, line, kind, owner, name in rs if not a.module or path.startswith(a.module)]
	print(f"{len(out)} call sites of {a.name}() (by name; receiver type not resolved)")
	limited(out, a.n)
	return len(out)


def callees(a, c):
	"""`callees SYMBOL`: print the names called from a method or class."""
	owner, name = a.sym.split(".", 1) if "." in a.sym else (None, a.sym)
	ss = c.execute("select s.id, s.owner, s.name, s.path, s.line from sym s where s.name=? and s.kind in ('method','ctor','class','function')"
	               + (" and s.owner=?" if owner else ""), (name, owner) if owner else (name,)).fetchall()
	for key, owner, name, path, line in ss[:5]:
		names = [r[0] for r in c.execute("select name from ref r where caller=? and (kind='call' or (kind='callx' and exists (select 1 from sym d "
		         f"where d.name=r.name and d.kind in ({_MARKS})))) group by name order by min(line)", (key,))]
		print(f"{path}:{line}  {owner}.{name}  calls: " + ", ".join(names[:a.n]) + (" ..." if len(names) > a.n else ""))
	if not ss:
		print("no such method")
	return min(len(ss), 5)
