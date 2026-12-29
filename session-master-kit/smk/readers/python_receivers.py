"""What a Python call belongs to, as far as one file shows it: see Site.receiver in base.py for the answers.

The visitor of python.py reports imports, assignments and calls in its one pass; sites() decides when every name of the file is known."""
import ast

from .base import Site, module_receiver

UNKNOWN = "?"
OWN = ("self", "cls")


def _class_name(name):
	"""NAME when it is written like a class (Name, not NAME), else None."""
	return name if name[:1].isupper() and not (len(name) > 1 and name.isupper()) else None


def _annotation(node):
	"""The class an annotation names (also `X | None`, `Optional[X]` and "X"), or None."""
	if isinstance(node, ast.BinOp) and isinstance(node.right, ast.Constant) and node.right.value is None:
		node = node.left
	if isinstance(node, ast.Subscript):
		if getattr(node.value, "id", getattr(node.value, "attr", "")) != "Optional":
			return None
		node = node.slice
	if isinstance(node, ast.Constant) and isinstance(node.value, str):
		return _class_name(node.value.rpartition(".")[2]) if node.value.replace(".", "").isidentifier() else None
	return _class_name(getattr(node, "id", None) or getattr(node, "attr", None) or "")


def _made(node):
	"""The class of a value written `Class(...)`, or None."""
	if not isinstance(node, ast.Call):
		return None
	return _class_name(getattr(node.func, "id", None) or getattr(node.func, "attr", None) or "")


class Receivers:
	"""The imports, variable types and calls of one file."""

	def __init__(self, path, rows, local):
		"""ROWS: the definitions found so far; LOCAL: the names declared or imported in the file. Both grow while the file is read."""
		self.rows, self.local = rows, local
		self.folder = path.replace("\\", "/").split("/")[:-1]
		self.around = {}	# definition -> the definition around it
		# (definition, name bound there by an import) -> [(module or the module of the member, member or "", whether the path starts at the top)]
		self.imports, self.star = {}, False
		self.types = {}	# (definition, variable or "self.attribute") -> types seen
		self.known = set()	# ids of the name nodes whose type assigned() has noted
		self.calls = []

	def declared(self, node, key, parent):
		"""A class or function NODE got the number KEY inside PARENT."""
		self.around[key] = parent
		if isinstance(node, ast.ClassDef):
			return
		args = node.args
		for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
			self._note(key, arg.arg, _annotation(arg.annotation) if arg.annotation else None)

	def _import(self, key, name, *found):
		"""NAME is FOUND in the definition KEY; of two imports in one place (`try` and `except`) either can be the one that counts."""
		known = self.imports.setdefault((key, name), [])
		if found not in known:
			known.append(found)

	def imported(self, node, key):
		"""`import a.b` or `import a.b as c` in the definition KEY."""
		for alias in node.names:
			self._import(key, alias.asname or alias.name, alias.name.replace(".", "/"), "", False)

	def imported_from(self, node, key):
		"""`from a.b import c` in the definition KEY."""
		base = self.folder[:max(0, len(self.folder) - node.level + 1)] if node.level else []
		module = "/".join([*base, *(node.module or "").split(".")]).strip("/")
		for alias in node.names:
			if alias.name == "*":
				self.star = True
			else:
				self._import(key, alias.asname or alias.name, module, alias.name, bool(node.level))

	def _note(self, key, name, kind):
		"""Remember one type of NAME in the definition KEY; None: not known."""
		self.types.setdefault((key, name), set()).add(kind)

	def _class_of(self, key):
		"""The number of the class around the definition KEY, or None."""
		while key is not None and self.rows[key].kind != "class":
			key = self.around.get(key)
		return key

	def assigned(self, node, key):
		"""An assignment in the definition KEY: `x = Class()`, `x: Class` and the same for `self.x`."""
		kind = _annotation(node.annotation) if isinstance(node, ast.AnnAssign) else self._value(key, node.value)
		for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
			if isinstance(target, ast.Name):
				self.known.add(id(target))
				self._note(key, target.id, kind)
			elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
				self._note(self._class_of(key), "self." + target.attr, kind)

	def _value(self, key, node):
		"""The class of an assigned value: `Class(...)`, or a variable of the same definition whose class is known."""
		if isinstance(node, ast.Name):
			kinds = self.types.get((key, node.id), ())
			return next(iter(kinds)) if len(kinds) == 1 else None
		return _made(node)

	def bound(self, node, key):
		"""The name NODE gets a value of unknown type in the definition KEY (loop, with, unpacking)."""
		if id(node) not in self.known:
			self._note(key, node.id, None)

	def called(self, func, line, kind, name, key, builtin):
		"""One call of NAME through the expression FUNC. BUILTIN: a bare name of a builtin function."""
		self.calls.append((line, kind, name, key, self._expression(func), builtin))

	@staticmethod
	def _expression(func):
		"""The part of the called expression that tells its owner: (form, name), or None."""
		if isinstance(func, ast.Name):
			return "bare", func.id
		value = func.value
		if isinstance(value, ast.Name):
			return "name", value.id
		if isinstance(value, ast.Call):
			if isinstance(value.func, ast.Name) and value.func.id == "super":
				return "super", ""
			made = _made(value)
			return ("type", made) if made else None
		parts = []
		while isinstance(value, ast.Attribute):
			parts.append(value.attr)
			value = value.value
		if not isinstance(value, ast.Name) or not parts:
			return None
		if value.id == "self" and len(parts) == 1:
			return "own", parts[0]
		return "path", ".".join([value.id, *reversed(parts)])

	def _scopes(self, key):
		"""The definitions whose names are seen in KEY, the innermost first; None: the file."""
		yield key
		while key is not None:
			key = self.around.get(key)
			if key is None or self.rows[key].kind != "class":	# a method does not see the names of its class
				yield key

	def _variable(self, key, name):
		"""The type of the variable NAME seen from the definition KEY: a class, UNKNOWN, or None when an import or nothing binds it."""
		for scope in self._scopes(key):
			kinds = self.types.get((scope, name))
			if kinds:
				return next(iter(kinds)) or UNKNOWN if len(kinds) == 1 else UNKNOWN
			if (scope, name) in self.imports:
				return None
		return None

	def _imported(self, key, name):
		"""What the import of NAME seen from the definition KEY binds, see self.imports; [] when there is none."""
		return next((self.imports[scope, name] for scope in self._scopes(key) if (scope, name) in self.imports), [])

	def _bare(self, name, key):
		"""The home of a function or class called by its bare NAME in the definition KEY."""
		found = self._imported(key, name)
		if found:
			return ",".join(dict.fromkeys(module_receiver(module, top) if member == name else UNKNOWN for module, member, top in found))
		return "=" if name in self.functions else UNKNOWN

	def _receiver(self, form, name, key, bases):
		"""The answer for one call inside the definition KEY."""
		if form == "bare":
			return self._bare(name, key)
		if form == "type":
			return name
		own = self._class_of(key)
		if form == "super":
			base = bases.get(own)
			return ",".join("^" + n for n in (base.parent, *base.interfaces) if n) or UNKNOWN if base else UNKNOWN
		if form == "own":
			return self._variable_of_class(own, name)
		if form == "path":
			found = [module_receiver(module, top) for module, member, top in self._imported(key, name) if not member]
			if found:
				return ",".join(found)
			last = _class_name(name.rpartition(".")[2])
			if last:
				return last
			head, _, tail = name.partition(".")
			return ",".join(module_receiver(f"{module}/{tail.replace('.', '/')}", top)
			                for module, member, top in self._imported(key, head) if not member) or UNKNOWN
		if name in OWN and own is not None:
			return self.rows[own].name
		kind = self._variable(key, name)
		if kind:
			return kind
		found = self._imported(key, name)
		if _class_name(name) and (not found or found[0][1]):
			return ",".join(dict.fromkeys(member or UNKNOWN for _, member, _ in found)) or name
		return ",".join(module_receiver(f"{module}/{member}".strip("/"), top) for module, member, top in found) or UNKNOWN

	def _variable_of_class(self, own, name):
		"""The type of `self.NAME` in the class numbered OWN."""
		kinds = self.types.get((own, "self." + name)) or self.types.get((own, name)) if own is not None else None
		return next(iter(kinds)) or UNKNOWN if kinds and len(kinds) == 1 else UNKNOWN

	def sites(self, bases):
		"""Every call as a Site; BASES: the bases of the classes by their number."""
		self.functions = {row.name for row in self.rows if row.kind in ("function", "class")}
		out = []
		for line, kind, name, key, expression, builtin in self.calls:
			if builtin and name not in self.local:
				continue
			out.append(Site(line, kind, name, key, self._receiver(*expression, key, bases) if expression else UNKNOWN))
		return tuple(out)
