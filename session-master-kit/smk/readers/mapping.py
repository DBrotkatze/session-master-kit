"""Bounded flattening and source positions for mappings."""
import bisect
import re
from .data import entry


def _scalar(v):
    """Display text of a JSON/YAML scalar (None for containers)."""
    if isinstance(v, (dict, list)):
        return None
    return str(v)


class Keys(dict):
    """A mapping that knows the line of each key."""

    def __init__(self):
        super().__init__()
        self.lines = {}

    def put(self, key, value, line):
        """Set KEY, written on LINE, to VALUE; returns VALUE."""
        self[key], self.lines[key] = value, line
        return value


class Items(list):
    """A list that knows the line of each item."""

    def __init__(self):
        super().__init__()
        self.lines = []

    def put(self, value, line):
        """Append VALUE, written on LINE; returns VALUE."""
        self.append(value)
        self.lines.append(line)
        return value


def _flatten(self, limit, obj, locate, dkind, out, path="", depth=0):
    """Depth-first flatten of a parsed JSON/YAML object into entries (scalars plus dict keys up to depth 2), bounded by the
    configured depth and entry limits; LOCATE(key) gives the line of the next occurrence of that key, unless the container knows its
    LINES (see Keys and Items)."""
    if len(out) >= self.entries or depth > self.depth:
        return
    lines = getattr(obj, "lines", None)
    items = obj.items() if isinstance(obj, dict) else enumerate(obj) if isinstance(obj, list) else ()
    for k, v in items:
        if len(out) >= self.entries:
            return
        key = str(k)
        line = lines[k] if lines else locate(key) if isinstance(obj, dict) else locate(None)
        p = "%s.%s" % (path, key) if path else key
        leaf = key if isinstance(obj, dict) else "%s[%s]" % (path.rsplit(".", 1)[-1], key)
        s = _scalar(v)
        if s is not None:
            if not s:
                continue
            out.append(entry(limit, line, dkind, dkind, leaf, path, "%s = %s" % (p, s), s[:self.value_limit]))
        else:
            if isinstance(obj, dict) and depth <= 1:
                out.append(entry(limit, line, dkind, dkind, leaf, path, "%s {%d}" % (p, len(v)), ""))
            _flatten(self, limit, v, locate, dkind, out, p, depth + 1)


def _locator(text):
    """Function(key) -> line of the next `"key"` (or `key:` / `key`) after the previous hit; the last line is reused when nothing is found."""
    nl = [m.start() for m in re.finditer("\n", text)]
    st = {"pos": 0, "line": 1}

    def locate(key):
        """Line of the next occurrence of KEY (None: keep the last line)."""
        if key is not None:
            quoted = re.compile('"%s"\\s*:' % re.escape(str(key))).search(text, st["pos"])  # a key, not an equal value
            for pat in ('"%s"' % key, key + ":", key):
                i = quoted.start() if quoted else text.find(pat, st["pos"])
                if i >= 0:
                    st["pos"], st["line"] = i + 1, bisect.bisect_left(nl, i) + 1
                    break
        return st["line"]
    return locate
