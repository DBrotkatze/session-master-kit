"""Small declaration readers with optional name-based call extraction."""
import re
from typing import Iterable, List, Tuple

from .base import Definition, Hierarchy, Options, Reader, Reference, Result, Site, Source
from .scan import C_STYLE, mask
from .syntax import CALL_RE, KEYWORDS, NEW_RE, QUAL_RE

_SKIP = KEYWORDS.union("function func fn fun def class struct enum interface typeof await async import from export require console".split())
_BASE = re.compile(r"\bextends\s+([\w.]+)")
_METHOD_REF = re.compile(r"::\s*([A-Za-z_]\w*)")
_INTERFACES = re.compile(r"\bimplements\s+([\w., ]+)")


_CONTAINERS = ("class", "struct", "trait", "object", "interface")
_UNFINISHED = re.compile(r"(?:[=(,:&|+\-*/.<]|\b(?:where|throws|extends|implements))$")
_CONTINUED = re.compile(r"[{:=.?&|+\-*/),]|(?:where|throws|extends|implements)\b")
_DECLARES = re.compile(r"\b(?:fun|func|fn|function|def|sub)\s+$")
_ANNOTATION = re.compile(r"@[\w.:]+\s*\([^()]*\)")
_BRACKET = re.compile(r"[(){]")
_QUALIFIER = re.compile(r"([\w$]*)\s*(?:\)|\]|!!|\?)*\s*(?:\.|::|->)\s*$")


class _Bodies:
    """The definitions whose braces are open, for languages in which a definition ends with its closing brace."""

    def __init__(self):
        """No open body, nothing waiting."""
        self.open = []  # (definition, name of the container or "", depth outside the body)
        self.waiting = None  # the same for a definition whose body has not begun
        self.parens, self.before = 0, ""

    def current(self):
        """The definition that the next call belongs to."""
        return self.waiting[0] if self.waiting else self.open[-1][0] if self.open else None

    def owners(self):
        """The names of the containers around, the innermost first."""
        return [name for _, name, _ in reversed(self.open) if name]

    def line(self, text):
        """A line begins: a definition without a body has ended when its text is complete and the line does not go on with it."""
        if self.waiting and self.parens <= 0 and not _UNFINISHED.search(self.before) and not _CONTINUED.match(text):
            self.waiting = None

    def declare(self, key, container, depth):
        """A definition was found on the line."""
        self.waiting, self.parens = (key, container, depth), 0

    def done(self, text, before, depth):
        """The line is over: BEFORE and DEPTH are the open braces before and after it. A brace inside the parameters begins no body."""
        self.before = text
        begins = False
        for found in _BRACKET.finditer(text):
            if found[0] == "{":
                begins = begins or self.parens <= 0
            else:
                self.parens += 1 if found[0] == "(" else -1
        if self.waiting and begins:
            outside = min(self.waiting[2], before)  # the parameters may have opened braces on the lines above
            if depth > outside:
                self.open.append((*self.waiting[:2], outside))
            self.waiting = None
        while self.open and depth <= self.open[-1][2]:
            self.open.pop()


class LineReader(Reader):
    """Share matching, owner tracking and graph construction across small readers."""
    SYNTAX = C_STYLE
    SUPPORTS = Reader.SUPPORTS + ("callers", "callees", "hier")
    RULES = ()
    METHOD_REFS = False	# `X::name` refers to a method
    BRACES = False	# a definition ends with its closing brace

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Match anchored grammar rules or a leading keyword and name."""
        for kind, pattern in self.RULES:
            match = pattern.match(line)
            if match:
                yield kind, match.group(1)
                return
        if self.PATTERNS:
            found = self._keyword(line)
            if found:
                yield found

    def supertypes(self, lines: List[str], n: int, text: str) -> Tuple[str, Tuple[str, ...]]:
        """The base class and the interfaces of the class declared in TEXT, line N of the masked LINES."""
        parent, interfaces = _BASE.search(text), _INTERFACES.search(text)
        return (parent.group(1).split(".")[-1] if parent else "",
                tuple(i.strip().split(".")[-1] for i in interfaces.group(1).split(",") if i.strip()) if interfaces else ())

    @staticmethod
    def receiver(text: str, start: int, name: str, owners: List[str]) -> str:
        """What the call of NAME at START can belong to (see Site): this file does not show more than its own names."""
        found = _QUALIFIER.search(text, max(0, start - 100), start)
        if not found:
            return ",".join(dict.fromkeys([*owners, *([name] if name[0].isupper() else ()), "=", "?"]))
        word = found[1]
        if word in ("this", "self", "$this"):
            return ",".join(owners) or "?"
        return word if word[:1].isupper() and not (len(word) > 1 and word.isupper()) else "?"

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Match masked lines and associate calls with the nearest declaration."""
        rows, refs, bases, sites = [], [], [], []
        current, owner, depth = None, "", 0
        bodies = _Bodies() if self.BRACES else None
        lines = mask(source.text, self.SYNTAX).split("\n")
        for n, (raw, line) in enumerate(zip(source.text.split("\n"), lines), 1):
            text = line.strip()
            if not text:
                continue
            if bodies:
                bodies.line(text)
                current, owner = bodies.current(), next(iter(bodies.owners()), "")
            names = set()
            for kind, name in self.declarations(text, raw.strip()):
                names.add(name)
                current = len(rows)
                if kind == "class":
                    bases.append(Hierarchy(current, *self.supertypes(lines, n, text)))
                member = owner if depth and kind != "class" else ""
                rows.append(Definition(n, kind, name, raw.strip()[:options.signature_limit], member))
                container = name if kind in _CONTAINERS else ""
                if bodies:
                    bodies.declare(current, container, depth)
                owner = container or owner
            before, depth = depth, max(0, depth + line.count("{") - line.count("}"))
            owners = [o for o in (bodies.owners() if bodies else ()) if o != owner]
            owners = [owner, *owners] if owner else owners
            if "callers" in self.SUPPORTS:
                for match in CALL_RE.finditer(text):
                    name = match.group(1)
                    if name in names and "=" not in _ANNOTATION.sub("", text[:match.start()]):
                        names.discard(name)  # the declaration itself
                    elif name not in _SKIP and not _DECLARES.search(text, max(0, match.start() - 20), match.start()):
                        refs.append(Reference(n, "call", name, current))
                        sites.append(Site(n, "call", name, current, self.receiver(text, match.start(), name, owners)))
                for kind, pattern in (("new", NEW_RE), ("qual", QUAL_RE)):
                    refs.extend(Reference(n, kind, m.group(1), current) for m in pattern.finditer(text))
                if self.METHOD_REFS:
                    refs.extend(Reference(n, "mref", m.group(1), current) for m in _METHOD_REF.finditer(text) if m.group(1) != "class")
            if bodies:
                bodies.done(text, before, depth)
            elif not depth:
                owner = ""
        return Result(tuple(rows), tuple(refs), tuple(bases), sites=tuple(sites))
