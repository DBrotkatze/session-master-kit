"""Make `rg` skip what a project's .smk-ignore names. rg does not know the file name, so it is handed over with --ignore-file:

- a started agent, whatever its CLI: RIPGREP_CONFIG_PATH names a small configuration of its project;
- the shell of a Claude session: a `rg` function which takes the nearest .smk-ignore at or above the working folder.

rg reads a pattern with a slash in front or inside from the folder it runs in; a plain name works from every folder."""
import os
import tempfile

from smk.search.ignored import NAME

MARK = b"# session-master: the next line is from the kit"

# An alias of the user stays and ends in the function; a function of the user is kept as smk_own_rg and called by it.
SHELL = """# session-master: rg skips what %(name)s names
if [ -n "$(unalias rg 2>/dev/null || :; unset -f rg 2>/dev/null || :; command -v rg 2>/dev/null)" ]; then
smk_body="$(typeset -f rg 2>/dev/null || :)"
case "$smk_body" in
*smk_top*) ;;
"") smk_own_rg() { command rg "$@"; } ;;
*) eval "smk_own_$smk_body" ;;
esac
unset smk_body
function rg {
	local smk_top="$PWD"
	while [ -n "$smk_top" ] && [ ! -f "$smk_top/%(name)s" ]; do smk_top="${smk_top%%/*}"; done
	if [ -n "$smk_top" ]; then smk_own_rg --ignore-file "$smk_top/%(name)s" "$@"; else smk_own_rg "$@"; fi
}
fi
""" % {"name": NAME}


def agent_env(env, top, work, cwd):
	"""Set RIPGREP_CONFIG_PATH in ENV for an agent of the project folder TOP which runs in CWD; a new configuration is written
	into its folder WORK.

	The lines of the user's own configuration stay. Without a .smk-ignore nothing changes."""
	mine = os.path.join(top, NAME)
	old = env.get("RIPGREP_CONFIG_PATH")
	lines = []
	if old:
		try:
			with open(os.path.join(cwd, old), "rb") as f:	# rg reads a relative path from the folder it runs in
				lines = f.read().splitlines()
		except OSError:
			pass
	# what the kit wrote for the starting agent may name another project
	kept = [line for number, line in enumerate(lines) if line != MARK and (not number or lines[number - 1] != MARK)]
	present = os.path.isfile(mine)
	if not present and kept == lines:
		return
	if present:
		kept += [MARK, b"--ignore-file=" + os.fsencode(mine)]
	if not kept:
		env.pop("RIPGREP_CONFIG_PATH", None)
		return
	with tempfile.NamedTemporaryFile("wb", prefix="ripgreprc-", dir=work, delete=False) as f:	# new each run, follows no link
		f.write(b"\n".join(kept) + b"\n")
	env["RIPGREP_CONFIG_PATH"] = f.name


def session_shell(environ):
	"""Add the `rg` function to the file whose lines a Claude session runs before each shell command (CLAUDE_ENV_FILE)."""
	path = environ.get("CLAUDE_ENV_FILE")
	if not path:
		return
	try:
		with open(path, "a+", encoding="utf-8", newline="\n") as f:
			f.seek(0)
			text = f.read()
			if SHELL not in text:	# a resumed or compacted session starts again
				f.write(("\n" if text and not text.endswith("\n") else "") + SHELL)
	except (OSError, UnicodeDecodeError):
		pass
