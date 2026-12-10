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
from harness.validate import run_fixture
from proposer.runner import validate, validation_artifacts, verified_library


class FixtureTimeoutTests(unittest.TestCase):
    def test_fixture_finishes_within_budget(self):
        with tempfile.TemporaryFile() as log:
            result = run_fixture([], ['printf', '%s', 'fixture complete'], 10, log)
            self.assertEqual(result.returncode, 0)
            log.seek(0)
            self.assertEqual(log.read(), b'fixture complete')

    def test_timeout_kills_fixture_process(self):
        with tempfile.TemporaryDirectory() as temp:
            pid = Path(temp) / 'pid'
            argv = ['sh', '-c', 'echo $$ > "$1"; exec sleep 10', 'fixture', str(pid)]
            with tempfile.TemporaryFile() as log, self.assertRaises(subprocess.TimeoutExpired):
                run_fixture([], argv, 0.25, log)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)


class FinalLibraryValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.h = self.run_dir / 'workspace/H0'
        self.hooks = self.h / 'hooks'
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
        shutil.copytree(self.h, folder / 'h-snapshot', symlinks=True)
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

    def test_hook_schema_rejects_invalid_settings_before_container_creation(self):
        self.hooks.mkdir()
        (self.hooks / 'check.py').write_text('print(1)')
        local = '/workspace/.claude/hooks/check.py'

        def settings(leaf, event='PreToolUse', **matcher):
            return {'hooks': {event: [dict({'hooks': [leaf]}, **matcher)]}}

        leaf = {'type': 'command', 'command': 'python3 ' + local, 'timeout': 1}
        bad = [
            {}, {'hooks': {}, 'env': {}}, {'hooks': []}, {'hooks': {'Stop': {}}},
            settings(leaf, event='SessionStart'), settings(leaf, matcher=1),
            settings(leaf, extra=1), {'hooks': {'Stop': [{'hooks': []}]}},
            settings({'type': 'command', 'command': 'python3 ' + local}),
            settings(dict(leaf, type='prompt')), settings(dict(leaf, another=1)),
            *(settings(dict(leaf, timeout=value)) for value in [0, 61, True, 1.5]),
            *(settings(dict(leaf, command=value)) for value in [
                '', 'python3 /tmp/tool.py', 'python3 /workspace/.claude/hooks/missing.py',
                'python3 /workspace/.claude/hooks/../hooks/check.py', 'cat ' + local,
                'echo ' + local, 'bash -c "true" ' + local, 'python3 -- -u ' + local,
                'python3 ' + local + '; true',
                'python3 ' + local + ' /workspace/.claude/hooks/missing.py']),
        ]
        for index, value in enumerate(bad):
            with self.subTest(settings=value):
                (self.h / 'settings.json').write_text(json.dumps(value))
                output = self.run_dir / str(index)
                output.mkdir()
                with self.assertRaisesRegex(ValueError, 'settings.json'):
                    validate([], {}, self.h, output)
                self.record('invalid-' + str(index), dict(status='passed', preflight_exit_code=0))
                self.assertFalse(verified_library(self.run_dir))

    def test_mounted_hook_sources_reject_dangling_and_escaping_symlinks(self):
        outside = self.run_dir / 'outside'
        outside.mkdir()
        (outside / 'config').write_text('{"hooks":{}}')
        for name, target in [('hooks', outside), ('settings.json', outside / 'config'),
                             ('hooks', outside / 'absent'), ('settings.json', outside / 'absent')]:
            with self.subTest(name=name, target=target):
                link = self.h / name
                link.symlink_to(target)
                output = self.run_dir / ('validate-' + name + target.name)
                output.mkdir()
                with self.assertRaisesRegex(ValueError, name):
                    validate([], {}, self.h, output)
                self.assertFalse(verified_library(self.run_dir))
                link.unlink()
        self.hooks.mkdir()
        (self.hooks / 'check.py').symlink_to(outside / 'config')
        (self.h / 'settings.json').write_text(json.dumps({'hooks': {'Stop': [{'hooks': [
            {'type': 'command', 'command': 'python3 /workspace/.claude/hooks/check.py', 'timeout': 5}]}]}}))
        with self.assertRaisesRegex(ValueError, 'check.py'):
            validate([], {}, self.h, self.run_dir / 'nested')

    def test_real_hook_execution_releases_only_the_matching_revision(self):
        self.hooks.mkdir()
        (self.hooks / 'check.py').write_text(
            'import json, sys, helper, unused\nassert helper.ok(json.load(sys.stdin))\n')
        (self.hooks / 'helper.py').write_text('def ok(data): return data["tool_name"] == "Write"\n')
        (self.hooks / 'unused.py').write_text('def ok(): return False\n')
        (self.hooks / 'emit.sh').write_text('read line && test "$line" = "{}" && test "$1" = ok\n')
        (self.hooks / 'data.json').write_text('{}')
        caps = self.script('cap/private/check', 'pass\n')
        leaf = {'type': 'command', 'command': '/usr/bin/python3 -u /workspace/.claude/hooks/check.py '
                                             '--input=/workspace/sample.json'}
        events = {event: [{'matcher': 'Write', 'hooks': [dict(leaf, timeout=60)]}]
                  for event in ['PreToolUse', 'PostToolUse', 'UserPromptSubmit']}
        events['Stop'] = [{'hooks': [
            {'type': 'command', 'command': 'python3 /workspace/.claude/skills/cap/private/check --brief', 'timeout': 1},
            {'type': 'command', 'command': 'bash /workspace/.claude/hooks/emit.sh ok', 'timeout': 5}]}]
        (self.h / 'config.json').write_text(json.dumps({'hooks': events}))
        (self.h / 'settings.json').symlink_to('config.json')
        result = dict(status='passed', preflight_exit_code=0, execution_exit_code=0)
        folder = self.record('fixture', result)
        evidence = folder / 'executions.jsonl'
        helper = ROOT / 'harness/fixture_tools'
        env = dict(os.environ, PATH=str(helper) + os.pathsep + os.environ['PATH'],
                   PYTHONDONTWRITEBYTECODE="1", H_VALIDATION_SKILLS=str(self.skills), H_VALIDATION_HOOKS=str(self.hooks),
                   H_VALIDATION_EXECUTIONS=str(evidence))
        subprocess.run(['bash', '-ec', """
            echo '{"tool_name":"Write"}' | python3 "$H_VALIDATION_HOOKS/check.py"
            echo '{}' | validate-script hooks/emit.sh ok
            python3 "$H_VALIDATION_SKILLS/cap/private/check" --brief
            cat "$H_VALIDATION_HOOKS/unused.py" >/dev/null
        """], env=env, check=True)
        self.assertEqual(validation_artifacts(self.run_dir)['untested_scripts'], ['hooks/unused.py'])
        self.assertFalse(verified_library(self.run_dir))
        subprocess.run(['python3', str(self.hooks / 'unused.py')], env=env, check=True)
        self.assertTrue(verified_library(self.run_dir))
        caps.write_text('pass  # revised')
        self.assertFalse(verified_library(self.run_dir))

    def test_absolute_symlink_inside_hooks_would_be_broken_in_container(self):
        self.hooks.mkdir()
        real = self.hooks / 'check.sh'
        real.write_text('exit 0')
        (self.hooks / 'alias.sh').symlink_to(real)
        self.record('fixture', dict(status='passed', preflight_exit_code=0, execution_exit_code=0),
                    [dict(exit_code=0, scripts=['hooks/check.sh', 'hooks/alias.sh'])])
        self.assertFalse(verified_library(self.run_dir))

    def test_legacy_hooks_capability_keeps_its_key_until_another_file_claims_it(self):
        program = self.script('hooks/scripts/check.sh', 'exit 0')
        success = dict(status='passed', preflight_exit_code=0, execution_exit_code=0)
        receipt = [dict(exit_code=0, scripts=['hooks/scripts/check.sh'])]
        self.record('capability', success, receipt)
        self.assertTrue(verified_library(self.run_dir))
        # A Python CLI can open an extensionless file in either mount.
        extless = program.with_name('check')
        program.rename(extless)
        extless.chmod(0o755)
        hook = self.hooks / 'scripts/check'
        hook.parent.mkdir(parents=True)
        hook.write_text('print(1)')
        self.record('ambiguous', success, [dict(exit_code=0, scripts=['hooks/scripts/check'])])
        self.assertFalse(verified_library(self.run_dir))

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
