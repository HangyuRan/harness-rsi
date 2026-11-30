"""Exercise the orchestration boundary without submitting jobs or contacting a model."""
from argparse import Namespace
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pipeline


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
        self.assertEqual(e.batch(1)+e.batch(2)+sum((e.batch(n) for n in range(3,10)),[]), e.order)
        self.assertEqual(len(set(e.order)), 128)
        e.preview = True
        opts = Namespace(action='sequence')
        out = io.StringIO()
        with redirect_stdout(out):
            pipeline.execute(e,opts)
        commands = out.getvalue().splitlines()
        self.assertEqual(sum('submit.sh' in s for s in commands), 2)
        self.assertLess(next(i for i,s in enumerate(commands) if 'stage_inputs.py' in s),
                        next(i for i,s in enumerate(commands) if 'runner.py' in s))
        self.assertIn('round-02',next(s for s in commands if 'round-02/site.env' in s))
        self.assertFalse(e.root.exists())

    def test_failed_actor_cannot_start_proposer(self):
        error = subprocess.CalledProcessError(1, 'submit.sh')
        with patch.object(self.e,'actor',side_effect=error), patch.object(self.e,'bootstrap') as proposer:
            with self.assertRaises(subprocess.CalledProcessError):
                pipeline.execute(self.e,Namespace(action='sequence'))
            proposer.assert_not_called()

    def test_submit_success_without_complete_task_report_is_not_completion(self):
        with patch.object(self.e,'prepare'), patch.object(self.e,'invocation'):
            with self.assertRaisesRegex(RuntimeError,'complete Actor report'):
                self.e.actor(1,None)

    def test_stage_auth_and_reproducible_command(self):
        with patch.dict(os.environ, {'BOOTSTRAP_OPENAI_API_KEY':'private-proposer',
                                      'OPENAI_API_KEY':'private-openai',
                                      'V2W_VISUAL_API_KEY':'private-judge',
                                      'ANTHROPIC_AUTH_TOKEN':'unrelated'}):
            with patch('subprocess.run',return_value=subprocess.CompletedProcess([],0)) as run:
                for private, expected in [('',set()),('judge',{'V2W_VISUAL_API_KEY'}),
                                          ('openai-judge',{'OPENAI_API_KEY','V2W_VISUAL_API_KEY'}),
                                          ('bootstrap',{'BOOTSTRAP_OPENAI_API_KEY'})]:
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
