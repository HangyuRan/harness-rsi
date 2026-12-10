"""Exercise both L1 denominators with local score records, without a judge."""
import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

PORTABLE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('portable_eval', PORTABLE / 'evaluate.py')
evaluate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluate)


class EvaluationTests(unittest.TestCase):
    def test_webuniverse_plan_and_deployment_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output, datasets = (root / name for name in ['results', 'evaluation', 'datasets'])
            name = 'webuniverse-00001'
            project = datasets / 'webpage' / name
            prototypes = project / 'prototypes'
            prototypes.mkdir(parents=True)
            for view in ('desktop', 'tablet', 'mobile'):
                (prototypes / f'{view}.jpg').touch()
            workflow = PORTABLE.parents[2] / 'data/l1-workflow.json'
            (project / 'workflow.json').write_bytes(workflow.read_bytes())
            tasks = root / 'tasks.txt'
            tasks.write_text(name + '\n')
            control = source / '_control'
            control.mkdir(parents=True)
            model = 'qwen-test'
            (control / 'experiment.json').write_text(json.dumps(dict(profile='webuniverse', projects=[name], model=model)))
            (control / 'state.json').write_text(json.dumps({'projects': {name: {'status': 'timeout'}}}))
            relative = Path('webpage/claude_code') / model
            workspace = source / relative / name
            (workspace / 'prototypes').mkdir(parents=True)
            (workspace / 'start.sh').touch()
            (workspace / 'evaluation_result.json').write_text('actor output')
            settings = dict(datasets=datasets, task_list=tasks, config=dict(model=model))
            projects, state, plan = evaluate.source_plan(source, settings)
            self.assertTrue(plan['ready'])
            self.assertEqual(plan['eligible_artifacts'], 1)
            engine = AsyncMock()
            asyncio.run(evaluate.legacy.evaluate(output, source, projects, state, engine, relative))
            result, target = engine.evaluate_single_project.await_args.args
            self.assertEqual((result['model'], result['workspace'], target.path), (model, output / relative / name, project))
            self.assertFalse((result['workspace'] / 'evaluation_result.json').exists())
            self.assertEqual((workspace / 'evaluation_result.json').read_text(), 'actor output')
            (prototypes / 'mobile.jpg').unlink()
            with self.assertRaisesRegex(ValueError, 'missing target screenshot'):
                evaluate.source_plan(source, settings)

    def test_present_and_absent_workspaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output, datasets = (root / name for name in ['inference', 'evaluation', 'datasets'])
            relative = Path('webpage/claude_code/qwen-test')
            projects = []
            state = {}
            for name in ['delivered', 'no-start-script', 'absent']:
                project = datasets / 'webpage' / name
                prototypes = project / 'prototypes'
                prototypes.mkdir(parents=True)
                views = ['desktop', 'tablet', 'mobile']
                for view in views:
                    (prototypes / f'{view}.jpg').touch()
                (project / 'workflow.json').write_text('[]')
                entry = SimpleNamespace(name=name, prototypes_dir=prototypes)
                projects.append(entry)
                state[name] = {'status': 'timeout'}
                workspace = output / relative / name
                workspace.mkdir(parents=True)
                if name != 'absent':
                    (source / relative / name).mkdir(parents=True)
                if name == 'delivered':
                    (workspace / 'start.sh').touch()
                    scoring = workspace / 'test_results/prototypes'
                    scoring.mkdir(parents=True)
                    for view in views:
                        (scoring / f'{view}_scores.json').write_text('[{"score": 0.5}, {"score": 1}]')
                        (scoring / f'{view}_actual.png').touch()
                status = 'success' if name == 'delivered' else 'error'
                (workspace / 'evaluation_result.json').write_text(json.dumps({'status': status}))
            evaluate.save_native_analysis(output, source, datasets, projects, relative)
            upstream = json.loads((output / 'upstream-analysis.json').read_text())
            stats = upstream['statistics']['webpage:claude_code:qwen-test']
            self.assertEqual(set(stats['projects']), {'delivered', 'no-start-script'})
            self.assertEqual(sorted(stats['desktop_scores']), [0, 0.75])
            fixed = evaluate.legacy.summarize(output, projects, state, datasets, relative)
            self.assertEqual(fixed['denominator_projects'], 3)
            self.assertEqual(fixed['scores_0_to_100']['visual_score'], 25)


if __name__ == '__main__':
    unittest.main()
