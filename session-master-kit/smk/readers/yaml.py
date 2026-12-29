"""YAML entries."""
import re
from .base import Options, Result, Source
from .data import DataReader, entry
from .mapping import Items, Keys, _flatten


def _uncommented(line):
    """LINE without its comment; a "#" inside a quoted value stays."""
    quote, skip = "", False
    for i, char in enumerate(line):
        if quote:
            if skip:
                skip = False
            elif char == "\\" and quote == '"' or char == quote == "'" and line[i + 1:i + 2] == "'":  # '' is a quote inside '...'
                skip = True
            elif char == quote:
                quote = ""
        elif char in "\"'" and (i == 0 or line[i - 1] in " \t[{,:"):
            quote = char
        elif char == "#" and i and line[i - 1] in " \t":
            return line[:i].rstrip()
    return re.sub(r"\s+#.*$", "", line) if quote else line


class YAMLReader(DataReader):
    """Read YAML entries."""
    NAME, LABEL = "yaml", "YAML"
    EXTENSIONS = ('.yaml', '.yml')

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Small indentation-based YAML reader (mappings, `- ` lists, scalars; no anchors/flow/multiline); entries like JSON."""
        limit = options.signature_limit

        text = source.text
        root = Keys()
        stack = [(-1, None, root)]  # (indent, key, or None for a list item; container)
        lines = text.split("\n")
        following, next_line = [""] * len(lines), ""
        for i in range(len(lines) - 1, -1, -1):
            following[i] = next_line
            if lines[i].strip() and not lines[i].lstrip().startswith("#"):
                next_line = lines[i]
        first = next((t.strip() for t in lines if t.strip() and not t.lstrip().startswith("#") and t.strip() not in ("---", "...")), "")
        if first == "-" or first.startswith("- "):  # the document is a list
            root = Items()
            stack = [(-1, None, root)]

        def below(li):
            """An empty container for what follows line LI."""
            return Items() if (following[li].strip() + " ").startswith("- ") else Keys()

        for li, ln in enumerate(lines):
            s = _uncommented(ln.rstrip("\r"))
            if not s.strip() or s.lstrip().startswith("#") or s.strip() in ("---", "..."):
                continue
            ind = len(s) - len(s.lstrip())
            body = s.strip()
            listed = body == "-" or body.startswith("- ")
            # the items of a key may stand in the column of the key
            while len(stack) > 1 and stack[-1][0] >= ind and not (listed and stack[-1][0] == ind and stack[-1][1] and isinstance(stack[-1][2], list)):
                stack.pop()
            parent = stack[-1][2]
            if listed:
                item = body[2:].strip()
                if not isinstance(parent, list):
                    continue
                m = re.match(r"([\w.\-/$]+):\s*(.*)$", item)
                if m:
                    d = parent.put(Keys(), li + 1)
                    stack.append((ind, None, d))
                    if m.group(2):
                        d.put(m.group(1), m.group(2).strip("'\""), li + 1)
                    else:  # what follows deeper than this key belongs to it
                        stack.append((ind + body.index(item), m.group(1), d.put(m.group(1), below(li), li + 1)))
                elif item:
                    parent.put(item.strip("'\""), li + 1)
                else:
                    stack.append((ind, None, parent.put(below(li), li + 1)))
                continue
            m = re.match(r"([\w.\-/$ ]+?):\s*(.*)$", body)
            if not m or not isinstance(parent, dict):
                continue
            k, v = m.group(1), m.group(2)
            if v == "":
                stack.append((ind, k, parent.put(k, below(li), li + 1)))
            else:
                parent.put(k, v.strip("'\""), li + 1)
        out = []
        _flatten(self, limit, root, None, "yaml", out)
        return Result(data=tuple(out))


READER = YAMLReader()
