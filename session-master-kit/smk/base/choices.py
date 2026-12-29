"""The label "(a)" of a choice in a question, for the commands, the ledger and the dashboard."""
import re

# What stands before a label: anything but a letter or a digit. Directly behind a word, as in "file(s)", a letter in brackets is none.
BEFORE = r"(?<![^\W_])"
# The label with the text of its button, which ends at a bracket, a semicolon or the line end; "(s)" behind a word stays in it.
BUTTON = re.compile(BEFORE + r"\([a-z]\)\s*(?:[^()\n;]|(?<=[^\W_])\([a-z]\))+", re.I)
