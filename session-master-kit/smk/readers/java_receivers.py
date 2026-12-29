"""The class whose method a Java call names, as far as the text of one file shows it.

Receivers(text, ...).at(position) answers for the call whose name starts there, with names separated by commas:
  Type        a class name: declared variable, parameter or field, `new Type()`, cast, static qualifier, or the enclosing classes of a
              call without receiver
  ^Type       `super.name()`: the class above
  +           `new name(`: the construction itself, listed as such elsewhere
  ?           not known from this file"""
import bisect
import re

from .syntax import simple_types

UNKNOWN, CONSTRUCTION = "?", "+"
IDENT = r"[A-Za-z_$][\w$]*+"
NAME = rf"(?:{IDENT}\s*+\.\s*+)*{IDENT}"
GENERIC = r"<(?:[^<>;(){}=]++|<(?:[^<>;(){}=]++|<[^<>;(){}=]*+>)*+>)*+>"
# possessive repeats: masked comments are long runs of blanks
DECLARED = re.compile(rf"(?<![\w$.@])({NAME})\s*+(?:{GENERIC}\s*+)?(?:\[\s*+\]\s*+)*+(?:\.\.\.\s*+)?(?<=[\s>\].])({IDENT})\s*+(?=[=;,:)\[]|->|$)")
PATTERN = re.compile(rf"\binstanceof\s++(?:final\s++)?({NAME})\s*+(?:{GENERIC}\s*+)?(?<=[\s>])({IDENT})")
MORE = re.compile(rf"\s*+,\s*+({IDENT})\s*+(?=[=;,])")
LAMBDA = re.compile(rf"(?:\(([\w$\s,]*+)\)|(?<![\w$])({IDENT}))\s*+->")
MADE = re.compile(rf"\s*+=\s*+(?:new\s++({NAME})\s*+(?:{GENERIC}\s*+)?\(|\(\s*+({NAME})\s*+(?:{GENERIC}\s*+)?\)\s*+[\w$(])")
CAST = re.compile(rf"\(\s*+\(\s*+({NAME})\s*+(?:{GENERIC}\s*+)?\)")
NEW_BEFORE = re.compile(rf"\bnew\s++({NAME})\s*+(?:{GENERIC}\s*+)?$")
NEW_QUALIFIED = re.compile(rf"\bnew\s++(?:{IDENT}\s*+\.\s*+)+$")
LOCAL_CLASS = re.compile(r"\b(?:class|interface|enum|record)\s+(\w+)([^;{}]*)$")
STATIC_IMPORT = re.compile(r"\bimport\s+static\s+[\w.]*?(\w+)\s*\.\s*(\w+|\*)\s*;")
CONDITION = re.compile(r"(?:if|while|for)")
HEAD = re.compile(r"\s*+(?:if|while|for|switch|synchronized)\s*+(?=\()")
LEAVES = re.compile(r"[;{})\s](?:return|throw|continue|break|yield)\b[^;{}]*;[\s}]*$")
ELSE = re.compile(r"\s*+else\b")
BODY = re.compile(r"\s*+(?:->\s*+)?(?:throws\s[\w$.,\s]*+)?(?=\{)")
SOLID = re.compile(r"\S")
TYPE_PARAMETERS = re.compile(rf"(?:\b(?:class|interface|record)\s+\w+\s*|\b(?:public|private|protected|static|final|default|abstract|synchronized)\s+|[;{{}}]\s*+)"
                             rf"({GENERIC})")
NOT_TYPES = frozenset("return new else throw yield do assert case instanceof package import goto extends implements throws final static "
                      "public private protected abstract default synchronized volatile transient permits break continue super".split())
NOT_VALUES = NOT_TYPES - {"super"}


def last(name):
	"""The simple name of a qualified type."""
	return re.split(r"\s*\.\s*", name)[-1]


def constant(name):
	"""True for a name written like a constant (MAX_SIZE), which is a value and no class."""
	return len(name) > 1 and name.isupper()


class Receivers:
	"""Scopes, declarations and class bodies of one masked source file, read once."""

	def __init__(self, text, classes):
		"""CLASSES: {position of the opening brace: (name, names of the direct supertypes, the superclass first)}."""
		self.text = text
		self.close, self.open = {}, {}
		self.bodies = dict(classes)	# opening brace: (names a bare call belongs to, superclass or "")
		self.own = set()
		stack, self.blocks = [], []	# blocks: (opening brace or paren, the one around it)
		around = {}
		for found in re.finditer(r"[{}()]", text):
			at, char = found.start(), found[0]
			if char in "{(":
				around[at] = stack[-1] if stack else -1
				stack.append(at)
				self.blocks.append(at)
			else:
				want = "{" if char == "}" else "("
				while stack and text[stack[-1]] != want:	# unbalanced text: the inner one is dropped
					stack.pop()
				if stack:
					self.close[stack[-1]] = at
					self.open[at] = stack.pop()
		self.around = around
		for at in self.blocks:
			if text[at] == "{" and at not in self.bodies:
				self._unnamed_body(at)
		self.bodies = {at: ((name, *(supers if at not in classes else ())), supers[0] if supers else "")
		               for at, (name, supers) in self.bodies.items()}
		self.body_starts = sorted(self.bodies)
		self.parameters = {name for found in TYPE_PARAMETERS.finditer(text)
		                   for name in re.findall(r"(?:^<|,)\s*(\w+)", re.sub(r"(?<=.)<.*?>", "", found[1]))}
		self.statics, self.wild = {}, []
		for found in STATIC_IMPORT.finditer(text):
			if found[2] == "*":
				self.wild.append(found[1])
			else:
				self.statics[found[2]] = found[1]
		self.variables = {}
		self._declarations()

	def _unnamed_body(self, at):
		"""Take the class body at AT of an anonymous class (`new Type() {`) or a class declared inside a method."""
		before = self.text[max(0, at - 300):at].rstrip()
		if before.endswith(")"):
			start = self.open.get(max(0, at - 300) + len(before) - 1)
			made = start is not None and NEW_BEFORE.search(self.text, max(0, start - 200), start)
			if made:
				self.bodies[at] = (last(made[1]), [last(made[1])])
			return
		found = LOCAL_CLASS.search(before)
		if found:
			supers = [name for part in re.findall(r"\b(?:extends|implements)\s+(.+?)(?=\bimplements\b|\bpermits\b|$)", found[2], re.S)
			          for name in simple_types(part)]
			self.bodies[at] = (found[1], supers)

	def _block(self, at):
		"""The innermost open brace or parenthesis around AT, or -1."""
		i = bisect.bisect_left(self.blocks, at) - 1
		at_block = self.blocks[i] if i >= 0 else -1
		while at_block >= 0 and self.close.get(at_block, len(self.text)) < at:
			at_block = self.around[at_block]
		return at_block

	def _declare(self, name, kind, at, scope):
		"""Remember that NAME, declared at AT, has the type KIND within SCOPE."""
		if kind in self.parameters or re.fullmatch(r"[A-Z]\d?", kind):
			kind = UNKNOWN
		self.variables.setdefault(name, []).append((scope, at, kind))

	def _declarations(self):
		"""Collect variables, parameters and fields with the part of the text where each name is valid."""
		text = self.text
		for found in DECLARED.finditer(text):
			kind, name = last(found[1]), found[2]
			if kind in NOT_TYPES or found[1].split(".")[0].strip() in NOT_TYPES or name in NOT_VALUES:
				continue
			at = found.start(2)
			block = self._block(at)
			if block < 0:
				continue
			if kind == "var":
				made = MADE.match(text, found.end(2))
				kind = last(made[1] or made[2]) if made else UNKNOWN
			scope = self._scope(block)
			self._declare(name, kind, at, scope)
			if text[block] == "{":
				more = MORE.match(text, found.end(2))
				while more:
					self._declare(more[1], kind, more.start(1), scope)
					more = MORE.match(text, more.end(1))
		for found in PATTERN.finditer(text):
			for scope in self._pattern_scopes(found.start(), found.start(2)):
				self._declare(found[2], last(found[1]), max(scope[0], found.start(2)), scope)
		for found in LAMBDA.finditer(text):
			end = self._statement(found.end())
			for part in (found[1] or found[2] or "").split(","):
				name = part.strip()
				if name and not re.search(r"\s", name) and name not in NOT_VALUES:
					self._declare(name, UNKNOWN, found.start(), (found.start(), end))

	def _statement(self, at):
		"""The end of the block or expression that starts at AT."""
		head = HEAD.match(self.text, at)
		while head and head.end() in self.close:	# the statement below `if (...)`
			at = self.close[head.end()] + 1
			head = HEAD.match(self.text, at)
		found = SOLID.search(self.text, at)
		if found and found[0] == "{":
			return self.close.get(found.start(), len(self.text))
		block = self._block(at)
		limit = self.close.get(block, len(self.text)) if block >= 0 else len(self.text)
		end = self.text.find(";", at, limit)
		return end if end >= 0 else limit

	def _pattern_scopes(self, at, name):
		"""[(start, end)] of the text in which the variable NAME of an `instanceof` at AT is valid: its statement; of a condition also what
		runs when it holds, or, when it is negated and left at once otherwise, what follows."""
		text = self.text
		block, negated = self._block(at), False
		while block >= 0 and text[block] == "(":
			before = self.back(block)
			word = self._word(before)[0] if before >= 0 else ""
			end = self.close.get(block, len(text))
			if CONDITION.fullmatch(word):
				then = self._statement(end + 1)
				if not negated:
					return [(block, then)]
				scopes, other = [(block, end)], ELSE.match(text, then + 1)
				if word == "while" or LEAVES.search(text, end, then + 1):
					outer = self._block(self.back(block))
					scopes.append((then, self.close.get(outer, len(text)) if outer >= 0 else len(text)))
				elif other:
					scopes.append((then, self._statement(other.end())))
				return scopes
			if word and word not in NOT_TYPES:	# an argument: valid in that argument list only
				return [(block, end)]
			negated ^= before >= 0 and text[before] == "!"
			block = self.around[block]
		return [(name, self._statement(name))] if block >= 0 else []

	def _scope(self, block):
		"""(start, end) of the text in which a name declared directly inside BLOCK is valid."""
		if self.text[block] == "(":
			end = self.close.get(block, len(self.text))
			head = BODY.match(self.text, end + 1)
			if head:
				return block, self.close.get(head.end(), len(self.text))
			return block, self._statement(end + 1)
		return block, self.close.get(block, len(self.text))

	def back(self, at):
		"""The position of the last character before AT that is no white space, or -1."""
		at -= 1
		while at >= 0 and self.text[at].isspace():
			at -= 1
		return at

	def _word(self, end):
		"""(identifier, its start) that ends at the position END, inclusive."""
		start = end + 1
		while start > 0 and (self.text[start - 1].isalnum() or self.text[start - 1] in "_$"):
			start -= 1
		return self.text[start:end + 1], start

	def _classes(self, at):
		"""The class bodies around AT, the innermost first."""
		found = [start for start in self.body_starts[:bisect.bisect_left(self.body_starts, at)] if self.close.get(start, len(self.text)) >= at]
		return found[::-1]

	def _variable(self, name, at, fields=False):
		"""The type of the variable NAME at the position AT, UNKNOWN when it has none here, None when no declaration is seen."""
		best = None
		for scope, declared, kind in self.variables.get(name, ()):
			field = scope[0] in self.bodies
			if scope[0] <= at <= scope[1] and (field or not fields and declared <= at):
				key = scope[0], declared
				if best is None or key > best[0]:
					best = key, kind
		return best and best[1]

	def bare(self, name, at):
		"""The classes a call of NAME without receiver can belong to."""
		if name in self.statics and name not in self.own:
			return self.statics[name]
		names = dict.fromkeys(n for start in self._classes(at) for n in self.bodies[start][0])
		if name not in self.own:
			names.update(dict.fromkeys(self.wild))
		return ",".join(names) or UNKNOWN

	def at(self, position, name):
		"""The receiver of the call NAME that starts at POSITION."""
		text = self.text
		at = self.back(position)
		if at >= 0 and text[at] == ">" and text[at - 1:at] != "-":	# this.<Type>name(
			start = text.rfind("<", max(0, at - 200), at)
			before = self.back(start) if start >= 0 else -1
			at = before if before >= 0 and text[before] == "." else at
		if at >= 0 and text[at] == ".":
			if NEW_QUALIFIED.search(text, max(0, position - 200), position):
				return CONSTRUCTION
			return self.expression(self.back(at), position)
		if at >= 0 and (text[at].isalnum() or text[at] in "_$") and self._word(at)[0] == "new":
			return CONSTRUCTION
		return self.bare(name, position)

	def expression(self, at, position):
		"""The type of the expression that ends at AT, the receiver of the call at POSITION."""
		text = self.text
		if at < 0:
			return UNKNOWN
		if text[at] == "]":
			start = text.rfind("[", max(0, at - 200), at)
			word, _ = self._word(self.back(start)) if start > 0 else ("", 0)
			return self._variable(word, position) or UNKNOWN if word else UNKNOWN
		if text[at] == ")":
			start = self.open.get(at)
			if start is None:
				return UNKNOWN
			made = NEW_BEFORE.search(text, max(0, start - 200), start)
			cast = made or CAST.match(text, start)
			return last(cast[1]) if cast else UNKNOWN
		word, start = self._word(at)
		if not word or word[0].isdigit():
			return UNKNOWN
		before = self.back(start)
		if before >= 0 and text[before] == ".":
			outer, _ = self._word(self.back(before))
			if word in ("this", "super"):
				return outer if word == "this" else "^" + outer
			if outer == "this":
				return self._variable(word, position, fields=True) or UNKNOWN
			return word if word[0].isupper() and not constant(word) else UNKNOWN
		if word in ("this", "super"):
			classes = self._classes(position)
			if not classes:
				return UNKNOWN
			names, parent = self.bodies[classes[0]]
			return ",".join(names) if word == "this" else "^" + parent if parent else UNKNOWN
		kind = self._variable(word, position)
		if kind is None and word[0].isupper() and (not constant(word) or re.search(rf"\bimport\s+[\w.]+\.{word}\s*;", text)):
			kind = word
		return kind or UNKNOWN
