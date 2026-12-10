"""Exercise the orchestration boundary without submitting jobs or contacting a model."""
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pipeline
from data import prepare
from proposer.stage_inputs import stage
from review.report import collect, write_json


class ControllerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        site = pipeline.load(pipeline.ROOT/'configs/site.example.json')
        site['paths']['output_root'] = str(root/'runs')
        self.site = root/'site.json'
        self.site.write_text(json.dumps(site))
        args = Namespace(config=pipeline.DEFAULT_CONFIG, site=self.site, dry_run=False)
        self.e = pipeline.Experiment(args)

    def test_sequence_preview_and_frozen_batches(self):
        e = self.e
        self.assertEqual(e.root.name, 'formal-v2')
        self.assertIsNone(e.amendment)
        self.assertEqual(e.batch(3), e.order[16:24])
        batches = [e.batch(n) for n in range(1, 11)]
        self.assertEqual([len(batch) for batch in batches], [8, 8, 8, 16, 16, 16, 16, 16, 16, 8])
        self.assertEqual(sum(batches, []), e.order)
        for n, batch in enumerate(batches, 1):
            self.assertEqual(prepare.selected(prepare.ORDER, n), batch)
        self.assertEqual(len(set(e.order)), 128)
        e.preview = True
        opts = Namespace(action='sequence')
        out = io.StringIO()
        with redirect_stdout(out):
            pipeline.execute(e,opts)
        commands = out.getvalue().splitlines()
        self.assertEqual(sum('submit.sh' in s for s in commands), 2)
        self.assertLess(next(i for i,s in enumerate(commands) if '--evidence-only' in s),
                        next(i for i,s in enumerate(commands) if 'stage_inputs.py' in s))
        self.assertLess(next(i for i,s in enumerate(commands) if 'stage_inputs.py' in s),
                        next(i for i,s in enumerate(commands) if 'runner.py' in s))
        staging = next(s for s in commands if 'stage_inputs.py' in s)
        self.assertIn(f'--datasets {e.storage(1)}/datasets', staging)
        self.assertNotIn('--instructions', staging)
        self.assertIn('round-02',next(s for s in commands if 'round-02/site.env' in s))
        self.assertTrue(all('--evidence-only' in s for s in commands if '--capture' in s))
        self.assertFalse(e.root.exists())

    def test_webuniverse_wall_seconds_per_job(self):
        self.assertEqual(self.e.actor_settings(3)['wall_seconds'], 9000)
        self.assertEqual(self.e.actor_settings(4)['wall_seconds'], 9000)

    def test_large_round_preview(self):
        e = self.e
        e.preview = True
        out = io.StringIO()
        with redirect_stdout(out), patch('subprocess.check_output') as queue:
            pipeline.execute(e, pipeline.cli().parse_args(['round', '--batch', '4', '--h', '@evolution']))
        submits = [shlex.split(line) for line in out.getvalue().splitlines() if 'submit.sh' in line]
        self.assertEqual(submits, [[str(pipeline.PORTABLE/'submit.sh'),
                                    str(e.storage(4)/'shards'/name/'site.env')]
                                   for name in ('shard-01', 'shard-02')])
        queue.assert_not_called()
        self.assertFalse(e.root.exists())

    def test_expired_shard_retries_and_requires_terminal_report(self):
        e = self.e
        base, ids = e.storage(4), e.batch(4)
        first, second = (base/'shards'/name for name in ('shard-01', 'shard-02'))
        job = first/'results/_control/slurm-job-id'
        job.parent.mkdir(parents=True)
        job.write_text('123')
        write_json(first/'results/report.json', [{'id': k, 'status': 'running'} for k in ids[:8]])
        write_json(second/'results/report.json', [{'id': k, 'status': 'timeout'} for k in ids[8:]])
        with patch.object(e, 'prepare'), patch.object(e, 'invocation', side_effect=lambda *_: job.write_text('124')) as submit, \
                patch('subprocess.check_output', return_value=''):
            with self.assertRaisesRegex(RuntimeError, 'shard-01/results/report.json'):
                e.actor(4, None)
        submit.assert_called_once_with(first, [pipeline.PORTABLE/'submit.sh', first/'site.env'])
        self.assertFalse((base/'results').exists())

    def test_parallel_shards_publish_stageable_round(self):
        e = self.e
        base, ids = e.storage(4), e.batch(4)
        model = e.actor_settings(4)['model']
        e.paths['benchmark_python'] = Path(sys.executable)
        datasets = base/'datasets'
        for key in ids:
            for folder in ('resources', 'prototypes'):
                (datasets/'webpage'/key/folder).mkdir(parents=True)
        (datasets/'selected.txt').write_text('\n'.join(ids) + '\n')
        h = self.site.parent/'H'
        (h/'capabilities').mkdir(parents=True)
        (h/'orchestrator.md').touch()
        outputs = []
        invoke = e.invocation

        def submit(directory, command):
            if command[0] != pipeline.PORTABLE/'submit.sh':
                return invoke(directory, command)
            _, site = command   # asynchronous submit.sh takes just the site file
            env = dict(pair.split('=', 1) for pair in shlex.split(site.read_text()))
            shard = base/'shards'/f'shard-{len(outputs)+1:02}'
            self.assertEqual(site, shard/'site.env')
            self.assertEqual(Path(env['V2W_DATASETS_DIR']), datasets)
            self.assertEqual(Path(env['V2W_CONFIG']), base/'actor.json')
            self.assertEqual(Path(env['V2W_H0_DIR']), base/'h-used')
            self.assertEqual(Path(env['V2W_TASK_LIST']), shard/'tasks.txt')
            self.assertEqual(pipeline.names(shard/'tasks.txt'), ids[len(outputs)*8:len(outputs)*8+8])
            output = Path(env['V2W_OUTPUT'])
            self.assertEqual(output, shard/'results')
            outputs.append(output)
            (output/'_control').mkdir(parents=True)
            (output/'_control/slurm-job-id').write_text(str(len(outputs)))

        def finish(output):
            projects = {}
            for key in pipeline.names(output.parent/'tasks.txt'):
                attempt = output/'_control/attempts'/key/'1'
                attempt.mkdir(parents=True)
                for file in ('receipt.json', 'actor-stream.jsonl', 'actor-seconds.txt', 'external-network.log'):
                    (attempt/file).touch()
                workspace = output/'webpage/claude_code'/model/key
                (workspace/'results').mkdir(parents=True)
                (workspace/'results'/f'{key}.json').touch()
                (workspace/'serve.sh').touch()
                (workspace/'start.sh').symlink_to('serve.sh')
                projects[key] = {'status': 'success', 'attempts': [{'number': 1, 'directory': str(attempt)}]}
            write_json(output/'_control/experiment.json', {'model': model, 'projects': list(projects)})
            write_json(output/'_control/state.json', {'projects': projects})
            write_json(output/'report.json', collect(output, model))

        def queue(*args, **kwargs):
            self.assertEqual(len(outputs), 2)
            finish(outputs[0])
            return '2\n'

        results = (base/'results').resolve()
        with patch.object(e, 'invocation', side_effect=submit), patch('subprocess.check_output', side_effect=queue), \
                patch('time.sleep', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                e.actor(4, h)
        self.assertFalse((results/'report.json').exists())
        # Resume with one completed shard and one job still in the queue.
        with patch.object(e, 'invocation', side_effect=submit), \
                patch('subprocess.check_output', side_effect=['2\n', '2\n', '']), \
                patch('time.sleep', side_effect=lambda _: finish(outputs[1])):
            e.actor(4, h)
        report = results/'report.json'
        rows = pipeline.load(report)
        # Recover a merge interrupted just before publication of the report.
        report.unlink()
        with patch.object(e, 'invocation', side_effect=submit), patch('subprocess.check_output', return_value=''):
            e.actor(4, h)
        self.assertEqual(pipeline.load(report), rows)
        self.assertEqual([row['id'] for row in rows], ids)
        self.assertEqual(rows, collect(results, model))
        projects = pipeline.load(results/'_control/state.json')['projects']
        self.assertEqual(list(projects), ids)
        self.assertEqual(pipeline.load(results/'_control/experiment.json'), {'model': model, 'projects': ids})
        self.assertTrue((results/'_control/run.lock').is_file())
        for i, row in enumerate(rows):
            key = row['id']
            attempt = Path(row['attempts'][0]['directory'])
            self.assertEqual(attempt, results/'_control/attempts'/key/'1')
            self.assertEqual(projects[key]['attempts'][0]['directory'], str(attempt))
            for path in (attempt/'external-network.log', Path(row['workspace'])/'start.sh'):
                self.assertEqual(path, path.resolve())
                self.assertTrue(path.samefile(outputs[i//8]/path.relative_to(results)))
        staged = base/'staged'
        stage(report, staged, datasets, experience_only=True, expected_ids=ids)
        self.assertEqual([row['id'] for row in pipeline.load(staged/'index.json')], ids)

    def test_failed_actor_cannot_start_proposer(self):
        error = subprocess.CalledProcessError(1, 'submit.sh')
        with patch.object(self.e,'actor',side_effect=error), patch.object(self.e,'bootstrap') as proposer:
            with self.assertRaises(subprocess.CalledProcessError):
                pipeline.execute(self.e,Namespace(action='sequence'))
            proposer.assert_not_called()

    def test_evaluate_and_tagged_batch_previews(self):
        formal = self.e.root/'round-01'
        tagged = self.e.root/'comparisons/h1/round-01'
        vision = self.e.root/'vision2web-l1'
        for args, stage, command in [
                (['evaluate'], vision, 'evaluate.sh'),
                (['evaluate', '--vision2web'], vision, 'evaluate.sh'),
                (['evaluate', '--batch', '1'], formal, 'evaluate.sh'),
                (['evaluate', '--batch', '3'], self.e.root/'round-03', 'evaluate.sh'),
                (['round', '--batch', '1', '--h', '/tmp/H', '--tag', 'h1'], tagged, 'submit.sh'),
                (['evaluate', '--batch', '1', '--tag', 'h1'], tagged, 'evaluate.sh'),
                (['review', '--batch', '1', '--tag', 'h1'], tagged, 'review.export')]:
            with self.subTest(args=args):
                opts = pipeline.cli().parse_args(['--site', str(self.site), '--dry-run', *args])
                e = pipeline.Experiment(opts)
                out = io.StringIO()
                with redirect_stdout(out):
                    pipeline.execute(e, opts)
                preview = out.getvalue()
                self.assertIn(command, preview)
                if command == 'evaluate.sh':
                    self.assertIn(f'--input {stage}/results --output {stage}/evaluation-official --tasks {stage}/tasks.txt --run', preview)
                else:
                    self.assertIn(str(stage), preview)
                if stage == tagged:
                    self.assertNotIn(str(formal), preview)
        self.assertFalse(self.e.root.exists())

    def test_tagged_round_lock_and_snapshots_are_local(self):
        opts = pipeline.cli().parse_args(['--site', str(self.site), 'round', '--batch', '1', '--tag', 'h0'])
        e = pipeline.Experiment(opts)
        stage = e.root/'comparisons/h0/round-01'
        with pipeline.stage_lock(e.root), pipeline.stage_lock(e.stage_directory(opts)), patch.object(e, 'actor'):
            pipeline.execute(e, opts)
        self.assertEqual({p.name for p in e.root.iterdir()}, {'controller.lock', 'comparisons'})
        for name in ('controller.lock', 'source-revision.txt', 'experiment.json', 'site.json', 'evolution-order.txt'):
            self.assertTrue((stage/name).is_file(), name)

    def test_batch_selection_and_tag_validation(self):
        parser = pipeline.cli()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['evaluate', '--batch', '1', '--vision2web'])
        for args in (['evaluate'], ['evaluate', '--vision2web'], ['review', '--vision2web']):
            with self.assertRaisesRegex(ValueError, '--batch'):
                pipeline.Experiment(parser.parse_args([*args, '--tag', 'h1']))
        for tag in ('', '.', '..', '../h1', '/tmp/H', 'a/b'):
            with self.assertRaisesRegex(ValueError, '--tag'):
                pipeline.Experiment(parser.parse_args(['round', '--batch', '1', '--tag', tag]))

    def test_evolution_dry_run_selects_one_cpu_stage(self):
        self.e.preview = True
        for args in (['--dry-run','evolve','--round','2','--prepare-only'],
                     ['evolve','--round','2','--dry-run']):
            opts = pipeline.cli().parse_args(args)
            self.assertTrue(opts.dry_run)
            out = io.StringIO()
            with redirect_stdout(out):
                pipeline.execute(self.e, opts)
            preview = out.getvalue()
            self.assertIn('runner.py --mode evolution', preview)
            self.assertIn('evolution/round-02', preview)
            self.assertEqual(preview.count('--evidence-only'), 2)
            self.assertEqual('--prepare-only' in preview, opts.prepare_only)
            self.assertNotIn('submit.sh', preview)
        self.assertFalse(self.e.root.exists())
        with self.assertRaises(ValueError):
            self.e.evolution_dir(1)

    def test_evolution_handoff_requires_prior_verified_output(self):
        run = self.e.root/'evolution/round-02/run'
        with patch('proposer.runner.verified_library',return_value=False) as gate:
            with self.assertRaisesRegex(ValueError,'Evolution'):
                self.e.h(3, Path('@evolution'))
            gate.assert_called_once_with(run, mode='evolution')
        with patch('proposer.runner.verified_library',return_value=True):
            self.assertEqual(self.e.h(3,Path('@evolution')),run/'workspace/H')

    def test_review_of_completed_batch_uses_recorded_h(self):
        self.e.preview = True
        stage = self.e.storage(3)
        stage.mkdir(parents=True)
        (stage/'h-source.json').write_text(json.dumps('/original/H1'))
        out = io.StringIO()
        with redirect_stdout(out):
            pipeline.execute(self.e, pipeline.cli().parse_args(['review', '--batch', '3', '--skip-capture']))
        self.assertIn(f'--skills {stage}/h-used/capabilities', out.getvalue())

    def test_proposer_review_reuses_terminal_capture_and_activity(self):
        e = self.e
        review = e.storage(1)/'review'
        for task in e.batch(1):
            capture = review/'review-captures'/task
            capture.mkdir(parents=True)
            (capture/'review-summary.json').write_text('{"result":"unavailable","views":{}}')
            evidence = review/'review-evidence'/task
            evidence.mkdir(parents=True)
            (evidence/'activity.json').write_text('{}')
        with patch.object(e, 'invocation') as invoke:
            e.review(1, evidence_only=True)
            invoke.assert_not_called()
            missing = e.batch(1)[-1]
            (review/'review-evidence'/missing/'activity.json').unlink()
            ids = e.batch(1)
            (review.parent/'tasks.txt').write_text('\n'.join(ids)+'\n')
            report = review.parent/'results/report.json'
            report.parent.mkdir()
            rows = [dict(id=name, status='success') for name in ids]
            report.write_text(json.dumps([*rows[:-1], dict(id=missing, status='running')]))
            with self.assertRaisesRegex(ValueError, 'terminal report'):
                e.review(1, evidence_only=True)
            invoke.assert_not_called()
            report.write_text(json.dumps(rows))
            e.review(1, evidence_only=True)
            _, cmd, _ = invoke.call_args.args
            self.assertIn('--capture', cmd)
            self.assertIn('--evidence-only', cmd)
            self.assertEqual([cmd[i+1] for i, v in enumerate(cmd) if v == '--task'], [missing])

    def test_evolution_preparation_keeps_historical_revision(self):
        r = self.e.root
        r.mkdir(parents=True)
        (r/'source-revision.txt').write_text('original-actor-revision\n')
        stage = self.e.evolution_dir(2)
        self.e.snapshot(stage)
        self.assertEqual((r/'source-revision.txt').read_text(), 'original-actor-revision\n')
        self.assertTrue((stage/'source-revision.txt').read_text().strip())

    def test_round_three_freezes_amendment_without_changing_earlier_inputs(self):
        original = pipeline.load(pipeline.DEFAULT_CONFIG)
        original['webuniverse']['order'] = str(prepare.ORDER)
        original['webuniverse']['batch_sizes'] = [8, 8] + [16]*7
        config = self.site.parent/'experiment.json'
        amendment = pipeline.DEFAULT_CONFIG.parent/'amendments/round-03.json'
        config.write_text(pipeline.json_text(original | {'batch_amendment': str(amendment)}))
        e = pipeline.Experiment(Namespace(config=config, site=self.site, dry_run=False))
        e.root.mkdir(parents=True)
        root_snapshot = e.root/'experiment.json'
        root_snapshot.write_text(pipeline.json_text(original))
        root_revision = e.root/'source-revision.txt'
        root_revision.write_text('original-actor-revision\n')
        old_evolution = e.evolution_dir(2)
        old_evolution.mkdir(parents=True)
        old_revision = old_evolution/'source-revision.txt'
        old_revision.write_text('reviewed-evolution-revision\n')
        with self.assertRaisesRegex(ValueError, 'source-revision'):
            pipeline.execute(e, pipeline.cli().parse_args(['evolve', '--round', '2']))

        expected = e.order[16:24]
        self.assertEqual(e.inputs(3), expected)
        selected = e.storage(3)/'datasets/selected.txt'
        selected.parent.mkdir(parents=True)
        selected.write_text('\n'.join(expected)+'\n')
        opts = pipeline.cli().parse_args(['prepare', '--batch', '3'])
        pipeline.execute(e, opts)
        pipeline.execute(e, opts)
        self.assertEqual((e.storage(3)/'tasks.txt').read_text().splitlines(), expected)
        effective = pipeline.load(e.storage(3)/'experiment.json')
        self.assertEqual(effective['webuniverse']['batch_sizes'], [8]*4 + [16]*6)
        self.assertEqual(pipeline.load(e.root/'amendments/round-03.json')['effective_from_round'], 3)
        self.assertEqual(root_snapshot.read_text(), pipeline.json_text(original))
        self.assertEqual(root_revision.read_text(), 'original-actor-revision\n')
        self.assertEqual(old_revision.read_text(), 'reviewed-evolution-revision\n')

    def test_submit_success_without_complete_task_report_is_not_completion(self):
        with patch.object(self.e,'prepare'), patch.object(self.e,'invocation'):
            with self.assertRaisesRegex(RuntimeError,'complete Actor report'):
                self.e.actor(1,None)

    def test_actor_snapshots_portable_hook_links(self):
        h = self.site.parent/'H'
        (h/'capabilities').mkdir(parents=True)
        (h/'orchestrator.md').touch()
        (h/'hook-settings').write_text('{"hooks":{}}')
        settings = h/'settings.json'
        settings.symlink_to(self.site)
        base = self.e.storage(2)
        base.mkdir(parents=True)
        with patch.object(self.e, 'prepare'), patch.object(self.e, 'invocation'):
            with self.assertRaisesRegex(ValueError, 'settings.json'):
                self.e.actor(2, h)
            self.assertFalse((base/'h-used').exists())
            settings.unlink()
            settings.symlink_to('hook-settings')
            with self.assertRaisesRegex(RuntimeError, 'complete Actor report'):
                self.e.actor(2, h)
        self.assertEqual((base/'h-used/settings.json').readlink(), Path('hook-settings'))

    def test_stage_auth_and_reproducible_command(self):
        with patch.dict(os.environ, {'BOOTSTRAP_OPENAI_API_KEY':'private-proposer',
                                      'OPENAI_API_KEY':'private-openai',
                                      'V2W_VISUAL_API_KEY':'private-judge',
                                      'ANTHROPIC_AUTH_TOKEN':'unrelated'}):
            with patch('subprocess.run',return_value=subprocess.CompletedProcess([],0)) as run:
                for private, expected in [('',set()),('judge',{'V2W_VISUAL_API_KEY'}),
                                          ('openai-judge',{'OPENAI_API_KEY','V2W_VISUAL_API_KEY'}),
                                          ('bootstrap',{'BOOTSTRAP_OPENAI_API_KEY'}),
                                          ('evolution',{'BOOTSTRAP_OPENAI_API_KEY'})]:
                    self.e.invocation(self.e.root,['true'],private=private)
                    env = run.call_args.kwargs['env']
                    self.assertEqual({k for k in ('V2W_VISUAL_API_KEY','OPENAI_API_KEY','BOOTSTRAP_OPENAI_API_KEY',
                                                   'ANTHROPIC_AUTH_TOKEN') if k in env},expected)
        for path in (self.e.root/'commands').iterdir():
            self.assertEqual(pipeline.load(path)['argv'], ['true'])
            self.assertNotIn('private-',path.read_text())

    def test_official_and_historical_judge_settings(self):
        official=self.e.env(None,None,'official')
        self.assertEqual(official['V2W_VISUAL_API_STYLE'],'chat_completions')
        self.assertEqual(official['V2W_VISUAL_MODEL'],'gemini-3-pro-preview')
        self.assertNotIn('V2W_VISUAL_REASONING_EFFORT',official)
        historical=self.e.env(None,None,'historical')
        self.assertEqual(historical['V2W_VISUAL_REASONING_EFFORT'],'medium')
        self.assertEqual(historical['V2W_VISUAL_API_STYLE'],'responses')


if __name__=='__main__':
    unittest.main()
