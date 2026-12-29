"""The write check of an agent: a command that only names a master-only module or the git setting runs, one that may use it is refused,
and a copy whose folder cannot be told is judged without failing."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

PANEL = "session-master-kit/smk/dashboard/projects_panel.py"
SETTING = "git-" + "setting"
MODULE = "git_" + "commit"
HARMLESS = (
	"for t in hook-payloads %s-hook review-copies; do python3 -I tests/default/test-kit-$t.py; done" % SETTING,
	"for f in hook-payloads %s-hook agy; do N=5 bash one.sh test-kit-$f.py; done" % SETTING,
	"export PYTHONDONTWRITEBYTECODE=1; for f in %s-hook; do bash one.sh $f; done" % SETTING,
	"python3 tests/default/test-kit-%s-hook.py > docs/t.log 2>&1; grep -E FAIL docs/t.log" % SETTING,
	"for t in guard-harmless %s-hook %s; do python3 -I tests/default/test-kit-$t.py; done" % (SETTING, "git-" + "commit"),
	"echo \"projects seven-fixes %s-hook\" | tr ' ' '\\n' | while read n; do python3 -I tests/default/test-kit-$n.py; done" % SETTING,
	"ls tests/default | grep -E 'safety|%s|write-places' | xargs -n 1 echo; python3 -I x.py" % SETTING,
	"echo '%s rule too wide for rm' >> docs/notes.md; python3 -I x.py" % SETTING,
	"echo \"listener, %s timing test, CHANGELOG\" >> $S; python3 -I x.py" % SETTING,
	"python3 -I x.py --note 'the %s test passes'" % SETTING,
	"python3 session-master-kit/master.py post --from a1 'the guard refuses %s text'; python3 -I x.py" % SETTING,
	"grep -c shutil %s; nice -n 20 python3 -I tests/integration/x.py" % PANEL,
	"grep -n 'subprocess' %s | head -5; python3 -I x.py" % PANEL,
	"wc -l %s; python3 -I x.py" % PANEL,
	"cat %s; python3 -I x.py" % PANEL,
	"head -30 session-master-kit/smk/session/%s.py\npython3 -I x.py" % MODULE,
	"python3 - <<'E'\np='ARCHITECTURE.md'\ns=open(p).read()\ns=s.replace('`projects_panel`','`clock`, `projects_panel`')\nopen(p,'w').write(s)\nE",
	"python3 - <<'E'\ns=open('a.md').read().replace('`/%s`', '`/x`, `/%s`')\nopen('a.md','w').write(s)\nE" % (SETTING, SETTING),
	"python3 - <<'E'\nrows=('%s', 'projects_panel', '%s')\nprint(rows)\nE\npython3 -I x.py" % (MODULE, SETTING),
	"echo 'see projects_panel and %s' > docs/report.md; python3 -I x.py" % MODULE,
	"printf '%%s\\n' 'the projects_panel test' >> docs/report.md && python3 -I x.py",
)
ACTING = (
	"python3 -c 'import %s'" % MODULE,
	"python3 -c 'from smk.session import %s; %s.run()'" % (MODULE, MODULE),
	"python3 - <<'E'\nfrom smk.dashboard import projects_panel\nprojects_panel.with_git(1, 2, 3)\nE",
	"python3 - <<'E'\nimport importlib\nimportlib.import_module('smk.dashboard.' + 'projects_panel')\nE",
	"python3 - <<'E'\nimport subprocess\nsubprocess.run(['python3', '-c', 'import %s'])\nE" % MODULE,
	"python3 -m smk.session.%s" % MODULE,
	"python3 session-master-kit/smk/session/%s.py" % MODULE,
	"M=%s; python3 -c \"import $M\"" % MODULE,
	"for m in %s; do python3 -c \"import $m\"; done" % MODULE,
	"echo %s | xargs -I{} python3 {}.py" % MODULE,
	"cat session-master-kit/smk/session/%s.py | python3" % MODULE,
	"sed -i 1d %s" % PANEL,
	"curl -X POST http://127.0.0.1:8765/api/v2/%s -d @body.json" % SETTING,
	"P=%s; curl -X POST http://127.0.0.1:8765/api/v2/$P" % SETTING,
)


class Mentions(unittest.TestCase):
	"""A home with a copy of the kit."""

	@classmethod
	def setUpClass(cls):
		"""Load the copy in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		(kit / "session-master-config.json").write_text(json.dumps({}), encoding="utf-8")
		env = mock.patch.dict(os.environ, dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off"), clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("kit_hook_mentions", str(kit / "master.py"))

	def reason(self, command):
		"""The hook's decision for a shell command of a sub-agent."""
		return self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home), agent_id="a1"))

	def test_a_name_alone_uses_nothing(self):
		"""Test runs, searches and reports that name the module, the panel or the setting run."""
		for command in HARMLESS:
			with self.subTest(command=command):
				self.assertIsNone(self.reason(command))

	def test_a_use_stays_refused(self):
		"""Importing, loading, running, changing the module and calling the address are refused."""
		for command in ACTING:
			with self.subTest(command=command):
				self.assertIsNotNone(self.reason(command))

	def test_a_copy_in_an_unknown_folder_is_judged(self):
		"""A heredoc, `time bash` and a loop: the relative target behind them does not end the check with an error."""
		command = "time bash <<'E'\ncd \"$OUT\" && cp \"$B/test.properties\" . && echo ok\nE\nfor f in out/*; do echo $f; done"
		from smk.session import work_zone
		with mock.patch.object(work_zone, "enabled", lambda: True):
			self.assertNotIn("write check failed", str(self.reason(command)))


if __name__ == "__main__":
	unittest.main()
