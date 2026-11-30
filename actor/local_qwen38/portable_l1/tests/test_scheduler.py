"""CPU regression tests for multi-wave batches and held dependency failures."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'level1'))
from scheduler import Scheduler


class Worker:
    def poll(self):
        return 0


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.fail = set()

    def poll_servers(self, now, restart, active_gpus):
        return [0, 1], []

    def start_worker(self, name, gpu, workspace, trace, receipt, directory, timeout):
        self.calls.append((name, gpu, timeout))
        result = {'status': 'dependency_error' if name in self.fail else 'success', 'actor_seconds': 0}
        receipt.write_text(json.dumps(result))
        if name not in self.fail:
            (workspace / 'start.sh').write_text('true')
            (workspace / 'results').mkdir()
            (workspace / 'results' / f'{name}.json').write_text('{}')
            for file in ['actor-seconds.txt', 'actor-stream.jsonl', 'dependency-preflight.log']:
                (directory / file).write_text('0')
        return {'proc': Worker()}

    def cleanup_worker(self, handle, forced):
        pass


class TestScheduler(unittest.TestCase):
    def scheduler(self, root, names, backend, sleep):
        cfg = {'model': 'fixture', 'gpu_count': 2, 'workers_per_gpu': 2, 'max_infrastructure_retries': 0,
               'worker_setup_allowance_seconds': 180, 'worker_cleanup_seconds': 30, 'task_timeout_seconds': 7200}
        return Scheduler(backend, root, names, {'test': True}, cfg, deadline=float('inf'), sleep=sleep)

    def test_dispatch_beyond_first_wave(self):
        names = [f'task{i}' for i in range(11)]
        backend = FakeBackend()
        with tempfile.TemporaryDirectory() as root:
            scheduler = self.scheduler(root, names, backend, self.observe)
            self.scheduler_instance = scheduler
            self.assertEqual(scheduler.run(), 0)
            self.assertEqual(backend.calls, [(name, i // 2 % 2, 7200) for i, name in enumerate(names)])
            self.assertEqual(scheduler.persist()['counts'], {'success': 11})

    def observe(self, delay):
        active = self.scheduler_instance.active.values()
        for gpu in [0, 1]:
            self.assertLessEqual(sum(entry['gpu'] == gpu for entry in active), 2)

    def test_dependency_error_holds_then_retries_without_spending_actor_time(self):
        backend = FakeBackend()
        backend.fail.add('broken')
        with tempfile.TemporaryDirectory() as root:
            def recover(delay):
                if scheduler.state['projects']['broken']['status'] == 'dependency_error':
                    self.assertFalse(scheduler.persist()['all_finished'])
                    self.assertNotIn('broken', scheduler.pending())
                    backend.fail.clear()
                    (Path(root) / '_control/retry-broken').touch()

            scheduler = self.scheduler(root, ['broken', 'healthy'], backend, recover)
            self.assertEqual(scheduler.run(), 0)
            self.assertEqual(backend.calls, [('broken', 0, 7200), ('healthy', 0, 7200), ('broken', 0, 7200)])
            attempts = scheduler.state['projects']['broken']['attempts']
            self.assertEqual([a['status'] for a in attempts], ['dependency_error', 'success'])
            self.assertTrue((Path(attempts[-1]['directory']) / 'previous-workspace').is_dir())


if __name__ == '__main__':
    unittest.main()
