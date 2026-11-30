"""Only successful execution against the delivered H can release Round 2."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from proposer.runner import validation_artifacts, verified_library


class FinalLibraryValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.h = self.run_dir / 'workspace/H0'
        self.skills = self.h / 'capabilities'
        self.skills.mkdir(parents=True)
        (self.h / 'orchestrator.md').write_text('orchestrator')
        (self.h.parent / 'bootstrap_report.md').write_text('report')
        (self.run_dir / 'run-result.json').write_text('{"status":"completed"}')

    def script(self, path, body):
        script = self.skills / path
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(body)
        return script

    def record(self, name, result, evidence=()):
        folder = self.run_dir / 'validation' / name
        folder.mkdir(parents=True)
        shutil.copytree(self.h, folder / 'h-snapshot')
        (folder / 'result.json').write_text(json.dumps(result))
        (folder / 'executions.jsonl').write_text(''.join(json.dumps(entry) + '\n' for entry in evidence))
        return folder

    def test_validation_follows_successful_executions_of_the_final_revision(self):
        self.script('one/scripts/tool.py', 'print(1)')
        second = self.script('two/scripts/tool.py', 'print(2)')
        success = dict(status='passed', preflight_exit_code=0, execution_exit_code=0)
        self.record('legacy', success)
        self.assertFalse(verified_library(self.run_dir))
        first = dict(exit_code=0, scripts=['one/scripts/tool.py'])
        both = dict(exit_code=0, scripts=['one/scripts/tool.py', 'two/scripts/tool.py'])
        self.record('partial', success, [first])
        self.record('ignored-child-error', success, [dict(both, exit_code=9)])
        self.record('ignored-fixture-error', dict(success, status='execution_failed', execution_exit_code=1), [both])
        self.record('preflight-only', dict(success, execution_exit_code=None), [both])
        self.assertFalse(verified_library(self.run_dir))
        artifacts = validation_artifacts(self.run_dir)
        self.assertEqual(artifacts['script_coverage']['two/scripts/tool.py'], [])
        self.assertEqual(artifacts['script_coverage']['one/scripts/tool.py'], ['validation/partial/result.json'])
        self.record('second', success, [dict(exit_code=0, scripts=['two/scripts/tool.py'])])
        self.assertTrue(verified_library(self.run_dir))
        second.write_text('print(3)')
        self.assertFalse(verified_library(self.run_dir))

    def test_documentation_only_needs_successful_preflight(self):
        self.script('instructions/SKILL.md', 'Procedure')
        self.script('instructions/contract.json', '{"interfaces":[]}')
        self.script('instructions/scripts/input.json', '{"value":1}')
        self.record('deps', dict(status='passed', preflight_exit_code=0, execution_exit_code=None))
        self.assertTrue(verified_library(self.run_dir))
        self.assertEqual(validation_artifacts(self.run_dir)['script_coverage'], {})

    def test_inventory_includes_declared_missing_and_unusual_scripts(self):
        self.script('tool/contract.json', '{"interfaces":[{"entrypoint":"commands/absent"}]}')
        self.script('tool/scripts/shebang', '#!/bin/sh\nexit 0')
        self.script('tool/scripts/program.bin', 'binary').chmod(0o755)
        self.script('tool/scripts/example.png', 'asset')
        self.script('tool/scripts/noexec.sh', 'exit 0')
        self.record('fixture', dict(status='passed', preflight_exit_code=0, execution_exit_code=0))
        self.assertFalse(verified_library(self.run_dir))
        self.assertEqual(set(validation_artifacts(self.run_dir)['script_coverage']),
                         {'tool/commands/absent', 'tool/scripts/shebang', 'tool/scripts/program.bin',
                          'tool/scripts/noexec.sh'})

    def test_fixture_observation(self):
        self.script('one/scripts/cli.py', 'import used, unused\nassert used.answer() == 42\n')
        self.script('one/scripts/used.py', 'def answer(): return 42\n')
        self.script('one/scripts/unused.py', 'def answer(): return 0\n')
        self.script('two/scripts/fail.py', 'raise SystemExit(9)\n')
        self.script('two/scripts/called.sh', 'test "$1" = ok\n')
        self.script('two/scripts/ignored.py', 'print(1)\n')
        helper = ROOT / 'harness/fixture_tools'
        report = self.run_dir / 'executions.jsonl'
        report.touch()
        env = dict(os.environ, PATH=str(helper) + os.pathsep + os.environ['PATH'],
                   H_VALIDATION_SKILLS=str(self.skills), H_VALIDATION_EXECUTIONS=str(report))
        shell = """
            set -eu
            python3 "$H_VALIDATION_SKILLS/one/scripts/cli.py"
            python3 "$H_VALIDATION_SKILLS/two/scripts/fail.py" || true
            cat "$H_VALIDATION_SKILLS/two/scripts/ignored.py" >/dev/null
            echo '{"exit_code":0,"scripts":["two/scripts/ignored.py"]}'
            validate-script two/scripts/called.sh ok
        """
        subprocess.run(['bash', '-c', shell], env=env, check=True, stdout=subprocess.PIPE)
        seen = {path for line in report.read_text().splitlines()
                for entry in [json.loads(line)] if entry['exit_code'] == 0 for path in entry['scripts']}
        self.assertEqual(seen, {'one/scripts/cli.py', 'one/scripts/used.py', 'two/scripts/called.sh'})


if __name__ == '__main__':
    unittest.main()
