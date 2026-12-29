"""HTML ids on start tags outside comments and raw script or style content."""
import re

from .base import Definition, Options, Reader, Result, Source
from .scan import Block, Quote, Syntax, mask


_VALUE = re.compile(r"""\s*(?:"([^"]+)"|'([^']+)'|([^\s"'<>]+))""")


# A comment, or a tag whose quoted values may hold ">"; an apostrophe in ordinary text is no quote.
_TAG = re.compile(r"""<!--.*?(?:-->|\Z)|<(/?)([A-Za-z][\w:-]*)(?=[\s/>])(?:"[^"]*"|'[^']*'|[^<>"'])*>""", re.S)


class HTMLReader(Reader):
    """Match attributes in masked tags and read values at their original offsets."""
    NAME, LABEL, EXTENSIONS = "html", "HTML", (".html", ".htm")
    SYNTAX = Syntax(blocks=(Block("<!--", "-->"),), quotes=(Quote('"', "", True), Quote("'", "", True)))

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Index literal id attributes without matching text inside other attributes."""
        rows, offset, number, pos = [], 0, 1, 0
        lines = source.text.split("\n")
        while tag := _TAG.search(source.text, pos):
            pos = tag.end()
            if not tag.group(2) or tag.group(1):  # a comment or a closing tag
                continue
            name = tag.group(2).lower()
            if name in ("script", "style", "textarea", "title"):  # their text holds no tags
                end = re.compile(r"(?i)</%s\s*>" % name).search(source.text, pos)
                pos = end.start() if end else len(source.text)
            masked = mask(tag.group(), self.SYNTAX)
            for marker in re.finditer(r"(?i)\sid\s*=", masked):
                at = tag.start() + marker.end()
                value = _VALUE.match(source.text, at, tag.end())
                if value:
                    number += source.text.count("\n", offset, at)
                    offset = at
                    key = next(x for x in value.groups() if x)
                    rows.append(Definition(number, "id", key, lines[number - 1].strip()[:options.signature_limit]))
        return Result(tuple(rows))


READER = HTMLReader()
