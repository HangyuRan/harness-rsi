"""The prepared Evolution workspace is the workspace used for execution and validation."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from proposer import runner


class EvolutionRunnerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.inputs = base / 'inputs'
        self.run_dir = base / 'run'
        self.binary = base/'codex'
        self.binary.touch()
        config = json.loads((ROOT/'configs/experiment.json').read_text())['bootstrap']
        self.cfg = base/'proposer.json'
        self.cfg.write_text(json.dumps(dict(config, image='fixture')))
        (self.inputs/'current_h/capabilities').mkdir(parents=True)
        self.original = self.inputs/'current_h/orchestrator.md'
        self.original.write_text('original harness')
        (self.inputs/'contract.schema.json').write_text('{}')
        (self.inputs/'memory/reports').mkdir(parents=True)
        (self.inputs/'memory/reports/bootstrap.md').write_text('historical report')
        (self.inputs/'memory/index.json').write_text(json.dumps({
            'rounds':[{'round':1,'directory':'round-01','index':'round-01/index.json','run_record':'round-01/run-record.json'}],
            'reports':[{'path':'reports/bootstrap.md'}]}))
        for group in ('new_experience','memory/round-01'):
            d = self.inputs/group
            exp = d/'experience/task'
            (exp/'task').mkdir(parents=True)
            for name in ('original-instruction.md','actor-prompt.txt'):
                (exp/'task'/name).write_text('input')
            (exp/'attempts/1').mkdir(parents=True)
            for name in ('stream.jsonl','native.jsonl','receipt.json'):
                (exp/'attempts/1'/name).write_text('{}\n')
            (exp/'workspace').mkdir()
            for name in ('resources','prototypes'):
                (exp/'task'/name).mkdir()
            row={'id':'task','task':'experience/task/task','generated_workspace':'experience/task/workspace',
                 'provided_resources':'experience/task/task/resources','reference_images':'experience/task/task/prototypes',
                 'attempts':[{'directory':'experience/task/attempts/1','actor_stream':'experience/task/attempts/1/stream.jsonl',
                              'native_trajectory':['experience/task/attempts/1/native.jsonl'],'receipt':'experience/task/attempts/1/receipt.json'}]}
            (d/'index.json').write_text(json.dumps([row]))
            (d/'run-record.json').write_text('[{"id":"task"}]')
        self.cli = ['--mode','evolution','--inputs',str(self.inputs),'--output',str(self.run_dir),
                    '--config',str(self.cfg),'--codex-bin',str(self.binary)]

    def prepare(self):
        with patch.object(sys, 'argv', ['runner.py', *self.cli, '--prepare-only']), \
             patch.dict('os.environ', {'BOOTSTRAP_OPENAI_API_KEY':''}), patch.object(subprocess,'run',side_effect=AssertionError):
            self.assertEqual(runner.main(),0)

    def test_prepare_once_and_launch_reviewed_copy(self):
        self.prepare()
        h = self.run_dir/'workspace/H/orchestrator.md'
        self.assertEqual(h.read_bytes(), self.original.read_bytes())
        h.write_text('reviewed copy')
        self.prepare()
        self.assertEqual(h.read_text(),'reviewed copy')
        self.assertEqual(self.original.read_text(),'original harness')
        self.assertFalse((self.run_dir/'workspace/evolution_report.md').exists())
        self.assertEqual((self.run_dir/'evolution_prompt.md').read_bytes(), (ROOT/'proposer/evolution_prompt.md').read_bytes())
        manifest=json.loads((self.run_dir/'launch.json').read_text())
        mounts={m['target']:m for m in manifest['mounts']}
        self.assertEqual(mounts['/inputs']['source'],str(self.inputs))
        self.assertEqual(mounts['/inputs']['mode'],'ro')
        self.assertEqual(mounts['/validation']['mode'],'ro')
        self.assertEqual(mounts['/work']['source'],str(self.run_dir/'workspace'))
        self.assertEqual(mounts['/work']['mode'],'rw')
        self.assertIn('/bootstrap-requests',mounts)
        (self.run_dir/'evolution_prompt.md').write_text('reviewed prompt')
        self.cfg.write_text('{}')
        with patch.object(sys,'argv',['runner.py',*self.cli]), \
             patch.dict('os.environ',{'BOOTSTRAP_OPENAI_API_KEY':'fixture'}), \
             patch.object(runner,'ensure_image'), patch.object(runner,'create_proposer') as create, \
             patch.object(runner,'execute',return_value={'status':'completed'}) as execute, patch.object(runner,'remove'):
            self.assertEqual(runner.main(),0)
            create.assert_called_once()
            execute.assert_called_once()
            plan, output, _, config = execute.call_args.args
            self.assertEqual(output, self.run_dir)
            self.assertEqual(Path(plan['prompt_stdin']).read_text(), 'reviewed prompt')
            self.assertEqual(config['model'], 'gpt-6.2-sol')
            self.assertEqual(plan['codex_exec'][-len(config['codex_arguments']):], config['codex_arguments'])
        self.assertEqual(h.read_text(),'reviewed copy')
        self.assertEqual((self.run_dir/'evolution_prompt.md').read_text(),'reviewed prompt')

    def test_preparation_checks_new_and_historical_indices(self):
        new = self.inputs/'new_experience'
        row = json.loads((new/'index.json').read_text())[0]
        (new/'run-record.json').write_text('[{"id":"different"}]')
        with self.assertRaisesRegex(ValueError, 'run-record'):
            runner.verify_inputs(self.inputs, 'evolution')
        (new/'run-record.json').write_text('[{"id":"task"}]')
        for field in ('reference_images', 'provided_resources', 'generated_workspace'):
            with self.subTest(field=field):
                (new/'index.json').write_text(json.dumps([{**row,field:'missing'}]))
                with self.assertRaises(FileNotFoundError):
                    runner.verify_inputs(self.inputs, 'evolution')
        (new/'index.json').write_text(json.dumps([{**row,'reference_images':'../current_h'}]))
        with self.assertRaises(ValueError):
            runner.verify_inputs(self.inputs, 'evolution')
        (new/'index.json').write_text(json.dumps([row]))
        for file in ('stream.jsonl','native.jsonl','receipt.json'):
            path = self.inputs/'memory/round-01/experience/task/attempts/1'/file
            with self.subTest(file=file):
                path.unlink()
                with self.assertRaises(FileNotFoundError):
                    runner.verify_inputs(self.inputs, 'evolution')
                path.write_text('{}\n')

    def test_bridge_and_final_gate_use_evolved_h(self):
        self.prepare()
        workspace=self.run_dir/'workspace'
        fixture=workspace/'validation/check'
        fixture.mkdir()
        out=self.run_dir/'validation/one'
        out.mkdir()
        check={'fixture':'validation/check','script':'check.sh'}
        bridge=runner.ValidationBridge([], self.run_dir, self.run_dir/'runtime/requests', {}, self.inputs, 'evolution')
        with patch.object(runner,'validate',return_value={'status':'passed'}) as validate:
            bridge.validate(out,check)
        args=validate.call_args.args
        self.assertEqual(args[2],workspace/'H')
        self.assertEqual(args[4:7],(fixture,'check.sh',self.inputs))
        (workspace/'evolution_report.md').write_text('evolution report')
        script = workspace/'H/capabilities/clock/scripts/check.py'
        script.parent.mkdir(parents=True)
        script.write_text('print(1)')
        shutil.copytree(workspace/'H',out/'h-snapshot')
        (out/'result.json').write_text('{"status":"passed","preflight_exit_code":0,"execution_exit_code":0}')
        (self.run_dir/'run-result.json').write_text('{"status":"completed"}')
        self.assertFalse(runner.verified_library(self.run_dir,mode='evolution'))
        (out/'executions.jsonl').write_text('{"exit_code":0,"scripts":["clock/scripts/check.py"]}\n')
        self.assertTrue(runner.verified_library(self.run_dir,mode='evolution'))
        self.assertFalse(runner.verified_library(self.run_dir))
        (workspace/'H/orchestrator.md').write_text('later revision')
        self.assertFalse(runner.verified_library(self.run_dir,mode='evolution'))


if __name__=='__main__':
    unittest.main()
