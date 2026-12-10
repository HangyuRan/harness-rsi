"""CPU regression tests for multi-wave batches and held dependency failures."""
import fcntl
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inference import Backend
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


class CrashedBackend(FakeBackend):
    def start_worker(self, name, gpu, workspace, trace, receipt, directory, timeout):
        self.calls.append((name, gpu, timeout))
        return {'proc': Worker()}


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

    def test_crash_charges_only_actor_interval_and_rounds_remaining_budget_down(self):
        backend = CrashedBackend()
        with tempfile.TemporaryDirectory() as root:
            scheduler = self.scheduler(root, ['task'], backend, self.fail)
            scheduler.clock = lambda: 100
            scheduler.begin('task', 0)
            attempt = scheduler.state['projects']['task']['attempts'][0]
            directory = Path(attempt['directory'])
            (directory / 'actor-seconds.txt').write_text('12.25')
            (directory / 'receipt.json').write_text('{"status":"infra_error","actor_seconds":0}')
            scheduler.clock = lambda: 172.25
            scheduler.finish('task', forced=True)
            self.assertEqual(attempt['actor_seconds'], 12.25)
            scheduler.begin('task', 0)
            self.assertEqual(backend.calls[-1][2], 7187)

    def test_restart_recovers_abandoned_attempt_and_does_not_grant_exhausted_retry(self):
        backend = CrashedBackend()
        with tempfile.TemporaryDirectory() as root:
            scheduler = self.scheduler(root, ['task'], backend, self.fail)
            scheduler.begin('task', 0)
            directory = Path(scheduler.state['projects']['task']['attempts'][0]['directory'])
            (directory / 'actor-seconds.txt').write_text('')  # Interrupted write from an older worker.
            (directory / 'receipt.json').write_text('{"actor_seconds":7199.25}')
            resumed = self.scheduler(root, ['task'], backend, self.fail)
            record = resumed.state['projects']['task']
            self.assertEqual(record['attempts'][0]['actor_seconds'], 7199.25)
            (Path(root) / '_control/retry-task').touch()
            self.assertNotIn('task', resumed.pending())
            resumed.begin('task', 0)
            self.assertEqual(len(backend.calls), 1)
            self.assertEqual(len(record['attempts']), 1)
            self.assertFalse(resumed.persist()['all_finished'])

    def test_legacy_attempt_with_stream_and_zero_charge_reduces_next_grant(self):
        backend = CrashedBackend()
        with tempfile.TemporaryDirectory() as root:
            scheduler = self.scheduler(root, ['task'], backend, self.fail)
            scheduler.begin('task', 0)
            record = scheduler.state['projects']['task']
            attempt = record['attempts'][0]
            attempt.pop('timeout_seconds', None)
            attempt.update(status='infra_error', elapsed_seconds=25.5, actor_seconds=0)
            record['status'] = 'infra_error'
            directory = Path(attempt['directory'])
            (directory / 'actor-stream.jsonl').touch()
            (directory / 'dependency-preflight.log').write_text('Exit code: 0\nElapsed: 20.0s\n')
            scheduler.persist()
            resumed = self.scheduler(root, ['task'], backend, self.fail)
            resumed.begin('task', 0)
            self.assertEqual(backend.calls[-1][2], 7194)

    def test_interruption_before_actor_stream_preserves_full_budget(self):
        backend = CrashedBackend()
        with tempfile.TemporaryDirectory() as root:
            scheduler = self.scheduler(root, ['task'], backend, self.fail)
            scheduler.clock = lambda: 100
            scheduler.begin('task', 0)
            scheduler.clock = lambda: 160
            scheduler.finish('task', forced=True)
            scheduler.begin('task', 0)
            self.assertEqual(backend.calls[-1][2], 7200)

    def test_interruption_with_actor_stream_charges_worker_elapsed(self):
        backend = CrashedBackend()
        with tempfile.TemporaryDirectory() as root:
            scheduler = self.scheduler(root, ['task'], backend, self.fail)
            scheduler.clock = lambda: 100
            scheduler.begin('task', 0)
            attempt = scheduler.state['projects']['task']['attempts'][0]
            (Path(attempt['directory']) / 'actor-stream.jsonl').touch()
            scheduler.clock = lambda: 112.25
            scheduler.finish('task', forced=True)
            self.assertEqual(attempt['actor_seconds_source'], 'worker_elapsed_upper_bound')
            scheduler.begin('task', 0)
            self.assertEqual(backend.calls[-1][2], 7187)

    def test_surviving_worker_holds_run_lock_until_it_exits(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            worker = directory / 'test-python'
            worker.write_text('#!/bin/sh\nexec /bin/sleep 20\n')
            worker.chmod(0o700)
            lock_path = directory / 'lock'
            with lock_path.open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                backend = Backend({'output': directory, 'python': worker, 'datasets': directory},
                                  {'gpu_count': 1, 'base_port': 31000, 'model': 'fixture'},
                                  [], 'key', {}, 'test', run_lock_fd=lock.fileno())
                proc = backend.start_worker('task', 0, directory, directory,
                                            directory/'receipt.json', directory, 2)['proc']
            try:
                with lock_path.open('a') as new_supervisor:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(new_supervisor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    proc.terminate()
                    proc.wait(timeout=5)
                    fcntl.flock(new_supervisor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                proc.kill()
                proc.wait(timeout=5)
                backend.pool.shutdown()


if __name__ == '__main__':
    unittest.main()
