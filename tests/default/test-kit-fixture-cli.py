#!/usr/bin/env python3
"""The in-process runner fixture_cli.py: a kit module changed to equal size and time runs as changed, a moved copy reports its
own path, a module without compiled files loads. Usage: python3 -I test-kit-fixture-cli.py KIT_PROJECT_ROOT"""
import atexit
import os
import shutil
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import fixture_cli
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitfix-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
SCRIPT = os.path.join(T, "load.py")
with open(SCRIPT, "w", encoding="utf-8") as f:
	f.write("""import importlib.util, sys
kit = sys.argv[1]
s = importlib.util.spec_from_file_location("smk_kit_loader", kit + "/kit_loader.py")
m = sys.modules["smk_kit_loader"] = importlib.util.module_from_spec(s)
s.loader.exec_module(m)
p = m.load("probe_mod", kit + "/probe_mod.py")
print(p.VALUE, p.where.__code__.co_filename)
sys.path.insert(0, sys.argv[2])
import fresh_mod
print(fresh_mod.X)
""")


def probe(name, value, state):
	"""Write VALUE into the probe module of the kit copy NAME, keeping the file's time; load it with the state folder STATE."""
	kit = os.path.join(T, name, "session-master-kit")
	if not os.path.isdir(kit):
		os.makedirs(kit)
		shutil.copy(os.path.join(SRC, "session-master-kit", "kit_loader.py"), kit)
	path = os.path.join(kit, "probe_mod.py")
	old = os.stat(path) if os.path.exists(path) else None
	with open(path, "w", encoding="utf-8") as f:
		f.write("VALUE = %d\n\n\ndef where():\n\tpass\n" % value)
	if old:
		os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
	fresh = os.path.join(T, name, state)
	os.makedirs(fresh, exist_ok=True)
	with open(os.path.join(fresh, "fresh_mod.py"), "w", encoding="utf-8") as f:
		f.write("X = 7\n")
	env = dict(os.environ, SESSION_MASTER_STATE_ROOT=os.path.join(T, state), CLAUDE_MASTER_DIR=os.path.join(T, state), HOME=T)
	r = fixture_cli.run([sys.executable, "-I", SCRIPT, kit, fresh], cwd=T, env=env, capture_output=True, text=True)
	return r.returncode, r.stdout.split("\n"), path, r.stderr


rc, out, path, err = probe("a", 1, "s1")
tkit.ok(rc == 0 and out[0] == "1 " + path and out[1] == "7", "first run", (rc, out, err[-600:]))
rc, out, path, err = probe("a", 2, "s1")
tkit.ok(rc == 0 and out[0] == "2 " + path, "changed file of equal size and time, same state folder", (rc, out, err[-600:]))
rc, out, path, err = probe("a", 3, "s2")
tkit.ok(rc == 0 and out[0] == "3 " + path, "changed file, fresh state folder", (rc, out, err[-600:]))
rc, out, path, err = probe("b", 3, "s3")
tkit.ok(rc == 0 and out[0] == "3 " + path, "moved copy reports its own path", (rc, out, err[-600:]))

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
