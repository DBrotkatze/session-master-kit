"""Markdown headings and bounded chunks."""
import re
from .base import Chunk, Options, Reader, Result, Source


_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])\s+(?=\S)")


def _chunks(source, size):
    """Split at headings outside fenced code."""
    lines = source.text.split("\n")
    stack = []  # (level, title)
    cur_start, cur_head, buf = 1, source.path.rsplit("/", 1)[-1], []
    fence = ""  # the opening run of backticks or tildes of the block being read
    column = 0  # where the text of the list item around begins
    blank = True
    out = []

    def flush(end):
        """Close the section being collected at line END and add its chunks to the output."""
        whole = "\n".join(buf)
        txt = whole.strip("\n")
        if txt.strip():
            lead = len(whole) - len(whole.lstrip("\n"))
            out.extend(_pieces(size, cur_start + lead, end, cur_head, txt))

    for i, ln in enumerate(lines, 1):
        mark = re.match(r"\s*(`{3,}|~{3,})(.*)$", ln)
        if not fence and ln.strip():
            item = _ITEM.match(ln)
            column = len(item[0].expandtabs(4)) if item else 0 if blank and not ln[0].isspace() else column
        blank = not ln.strip()
        if mark and not fence:
            indent = len(ln[:mark.start(1)].expandtabs(4))
            # ```x``` in a line opens nothing, and four columns inside the text around are literal text
            if not (mark[1][0] == "`" and "`" in mark[2]) and indent < column + 4:
                fence = mark[1]
        elif mark and mark[1].startswith(fence) and not mark[2].strip():
            fence = ""
        m = None if fence else re.match(r"^(#{1,6})\s+(.*\S)\s*$", ln)
        if m:
            flush(i - 1)
            lvl = len(m.group(1))
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, m.group(2)))
            cur_head = " > ".join(t for _, t in stack)
            cur_start, buf = i, [ln]
        else:
            buf.append(ln)
    flush(len(lines))
    return out


def _pieces(size, l1, l2, head, txt):
    """Split one section into chunks of about size bytes (at blank lines when possible); returns (l1, l2, heading, text) tuples."""
    if len(txt) <= size * 1.4:
        return [Chunk(l1, l2, head, txt)]
    res, cur, cur_len, start = [], [], 0, l1
    for k, ln in enumerate(txt.split("\n")):
        cur.append(ln)
        cur_len += len(ln) + 1
        if cur_len >= size and (ln.strip() == "" or cur_len >= size * 1.4):
            res.append(Chunk(start, l1 + k, head, "\n".join(cur)))
            start, cur, cur_len = l1 + k + 1, [], 0
    if "".join(cur).strip():
        res.append(Chunk(start, l2, head, "\n".join(cur)))
    return res


class MarkdownReader(Reader):
    """Read headings and preserve the line range of each chunk."""
    NAME, LABEL, ROLE = "markdown", "Markdown", "document"
    FILENAMES = ("README.md",)
    EXTENSIONS = (".md",)
    SUPPORTS = ("section", "toc", "q")
    GLOBS = ("README.md", "docs/**/*.md")

    def __init__(self, size: int = 1500) -> None:
        """Set the soft character limit per chunk."""
        self.size = size

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Return document chunks for this source."""
        return Result(chunks=tuple(_chunks(source, self.size)))


READER = MarkdownReader()
