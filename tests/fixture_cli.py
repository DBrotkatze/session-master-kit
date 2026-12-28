"""Run sequential fixture commands in-process. Tests of processes or concurrent writers still start real children."""
import io
import os
import runpy
import subprocess
import sys
import threading
import traceback
from unittest.mock import patch

from functools import lru_cache
from importlib.machinery import SourceFileLoader


_original = SourceFileLoader.source_to_code


@lru_cache(maxsize=256)
def _compiled(source, path, optimize):
	"""Keep only code objects. Both filename and exact source bytes must match."""
	return _original(None, source, path, _optimize=optimize)


def _compile(loader, source, path, *fullname, _optimize=-1):
	cls = type(loader)
	if cls.__name__ == "_Loader" and cls.__module__ == "smk_kit_loader" and type(source) is bytes and not fullname:
		return _compiled(source, path, _optimize)
	return _original(loader, source, path, *fullname, _optimize=_optimize)


def run(cmd, *, cwd, env, entry=None, input=None, text=False, encoding=None, stderr=None, **options):
	"""Run a script or a shared fixture entry point and restore the environment, imports and streams."""
	if threading.current_thread() is not threading.main_thread() or cmd[1] != "-I" or cmd[2].startswith("-"):
		return subprocess.run(cmd, cwd=cwd, env=env, input=input, text=text, encoding=encoding, stderr=stderr, **options)
	argv = [os.fspath(a) for a in cmd[2:]]
	data = input.encode("utf-8") if isinstance(input, str) else input or b""
	stdin = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8")
	stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
	error = stdout if stderr == subprocess.STDOUT else io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
	here, rc = os.getcwd(), 0
	try:
		os.chdir(cwd)
		with patch.object(SourceFileLoader, "source_to_code", _compile), \
		     patch.dict(os.environ, env, clear=True), patch.dict(sys.modules), \
		     patch.multiple(sys, argv=argv, path=list(sys.path), stdin=stdin, stdout=stdout, stderr=error, dont_write_bytecode=True):
			sys.modules.pop("smk_kit_loader", None)
			try:
				if entry is None:
					runpy.run_path(argv[0], run_name="__main__")
				else:
					entry()
			except SystemExit as ex:
				if ex.code is None or isinstance(ex.code, int):
					rc = ex.code or 0
				else:
					print(ex.code, file=error)
					rc = 1
	finally:
		os.chdir(here)
	out, err = stdout.buffer.getvalue(), error.buffer.getvalue()
	if text or encoding:
		# Match subprocess text mode, including newline conversion on Windows.
		out, err = (b.decode(encoding or "utf-8").replace("\r\n", "\n").replace("\r", "\n") for b in (out, err))
	result = subprocess.CompletedProcess(cmd, rc, out, None if error is stdout else err)
	if options.get("check"):
		result.check_returncode()
	return result


def code(source, argv, **options):
	"""Run `python -I -c SOURCE ARGV` in this process: the kit modules of the fixture are loaded anew for the call."""
	def entry():
		for name in [n for n in sys.modules if n == "master" or n == "smk" or n.startswith("smk.")]:
			del sys.modules[name]
		try:
			exec(compile(source, "<fixture>", "exec"), {"__name__": "__main__"})
		except Exception:	# as in a process of its own: a traceback and exit code 1
			traceback.print_exc()
			sys.exit(1)
	return run([sys.executable, "-I", "<fixture>", *argv], entry=entry, **options)
