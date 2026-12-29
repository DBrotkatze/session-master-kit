"""Kotlin declarations."""
import re
from typing import Iterable, List, Tuple

from .line import LineReader
from .scan import TRIPLE_QUOTES


HEADER_LINES = 40  # of a class header
_KINDS = {"class": "class", "interface": "class", "object": "class", "fun": "function", "typealias": "type"}
_DECLARATION = re.compile(r"(?:@[\w.:]+(?:\([^()]*\))?\s+|(?:internal|open|abstract|data|sealed|enum|inline|suspend|override|private|protected|public"
                          r"|actual|expect|final|operator|infix|tailrec|external|annotation|value|inner|companion|fun(?=\s+interface\b))\s+)*"
                          r"(?:(class|interface|object|fun|typealias)\b\s*(?:<[^()]*?>\s*(?=[\w`]))?)"
                          r"(?:(?:[\w.]|<[^()]*?>|\?)+\.(\w+|`[^`]+`)|(\w+|`[^`]+`))")
_GOES_ON = re.compile(r"\s*(?:[,:(]|by\b|constructor\b)")


class KotlinReader(LineReader):
    """Identify Kotlin declarations in source order."""
    NAME, LABEL = 'kotlin', 'Kotlin'
    SYNTAX = TRIPLE_QUOTES
    METHOD_REFS = True
    EXTENSIONS = ('.kt', '.kts')
    BRACES = True

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """A declaration after annotations and modifiers. Type parameters and the receiver of an extension are no part of the name."""
        found = _DECLARATION.match(line)
        if found:
            yield _KINDS[found[1]], (found[2] or found[3]).strip("`")

    def supertypes(self, lines: List[str], n: int, text: str) -> Tuple[str, Tuple[str, ...]]:
        """The types after the colon of the header, which may take several lines: the one with arguments is the base class."""
        header = "\n".join(lines[n - 1:n + HEADER_LINES])
        found = _DECLARATION.search(header)
        parts, depth, listing = [""], 0, False
        for at in range(found.end() if found else len(header), len(header)):
            char = header[at]
            if not depth and (char == "{" or char == "\n" and not _GOES_ON.match(header, at) and not header[:at].rstrip().endswith((",", ":"))):
                break
            depth += (char in "(<[") - (char in ")]" or char == ">" and header[at - 1] != "-")
            if not depth and char == ":" and not listing:
                listing = True
            elif not depth and char == "," and listing:
                parts.append("")
            elif listing:
                parts[-1] += char
        parent, interfaces = "", []
        for part in parts:
            name = re.match(r"\s*(?:@[\w.]+\s+)*([\w.]+)", part)
            if name and "(" in re.split(r"\bby\b", part)[0] and not parent:
                parent = name[1].split(".")[-1]
            elif name:
                interfaces.append(name[1].split(".")[-1])
        return parent, tuple(interfaces)


READER = KotlinReader()
