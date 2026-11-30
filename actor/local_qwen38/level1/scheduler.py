"""Bounded queue orchestration, independent of model serving and benchmark code."""
import json
import math
import os
import time
from collections import Counter
from pathlib import Path

TERMINAL = {'success', 'failed', 'timeout'}


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name+'.tmp')
    with tmp.open('w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def read_receipt(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def seconds(value):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def preflight_duration(path):
    try:
        lines = path.read_text(errors='replace').splitlines()
    except OSError:
        return None
    if lines and lines[-1].startswith('Elapsed: ') and lines[-1].endswith('s'):
        return seconds(lines[-1][len('Elapsed: '):-1])
    return None


def account_actor_time(attempt, directory, receipt, limit, monotonic_end=None):
    try:
        measured = seconds((directory / 'actor-seconds.txt').read_text())
    except OSError:
        measured = None
    if measured is not None:
        return measured, 'actor-seconds.txt'
    for record in (receipt, attempt):
        reported = seconds(record.get('actor_seconds'))
        if reported:
            return reported, 'reported'

    # Only the host writes this marker. The Actor can modify its workspace clock.
    path = directory / 'actor-clock.json'
    if path.exists():
        clock = read_receipt(path)
        if monotonic_end is None:  # Supervisor resumed, possibly on another node.
            end, start = time.time(), seconds(clock.get('start_timestamp'))
        else:
            end, start = monotonic_end, seconds(clock.get('start_monotonic'))
        if start is not None and end > start:
            return min(limit, end - start), 'host_clock_upper_bound'
        return limit, 'unreadable_host_clock'

    # Legacy adapters opened the host stream before starting the Actor. Without
    # a start timestamp the worker lifetime bounds its unmeasured Actor time.
    if 'timeout_seconds' not in attempt and (directory / 'actor-stream.jsonl').exists():
        elapsed = seconds(attempt.get('elapsed_seconds'))
        preflight_log = directory / 'dependency-preflight.log'
        preflight = seconds(receipt.get('dependency_seconds'))
        if preflight is None:
            preflight = preflight_duration(preflight_log)
        if elapsed is not None:
            # Legacy records rounded worker duration to 0.01s and preflight to 0.001s.
            bound = elapsed + 0.005
            if preflight is not None and preflight <= bound:
                bound -= max(0, preflight - 0.0005)
            return min(limit, bound), 'worker_elapsed_upper_bound'
        if preflight is not None and preflight_log.is_file():
            bound = time.time() - preflight_log.stat().st_mtime
            if bound > 0:
                return min(limit, bound), 'time_since_preflight_upper_bound'
        return limit, 'unknown_actor_interval'
    return 0, 'actor_not_started'


class Scheduler:
    def __init__(self, backend, output, projects, experiment, config, deadline,
                 clock=time.monotonic, sleep=time.sleep):
        self.backend, self.output, self.config = backend, Path(output), config
        self.clock, self.sleep, self.deadline = clock, sleep, deadline
        self.control = self.output/'_control'
        self.control.mkdir(parents=True, exist_ok=True)
        manifest = self.control/'experiment.json'
        if manifest.exists() and json.loads(manifest.read_text()) != experiment:
            raise ValueError('Experiment configuration changed; use a new output directory')
        atomic_json(manifest, experiment)
        path = self.control/'state.json'
        self.state = json.loads(path.read_text()) if path.exists() else {
            'projects': {p: {'status': 'pending', 'attempts': []} for p in projects}}
        if set(self.state['projects']) != set(projects):
            raise ValueError('Stored task set differs from the current dataset')
        for name, record in self.state['projects'].items():
            if record['status'] in TERMINAL:
                continue
            if record['status'] == 'running':
                record['status'] = 'interrupted'
                record['attempts'][-1]['status'] = 'interrupted'
                record['attempts'][-1]['reason'] = 'Previous supervisor disappeared'
            available = config['task_timeout_seconds']
            for attempt in record['attempts']:
                if 'actor_seconds_source' not in attempt:
                    directory = self.control/'attempts'/name/str(attempt['number'])
                    used, source = account_actor_time(attempt, directory, read_receipt(directory/'receipt.json'),
                                                      attempt.get('timeout_seconds', max(0, available)))
                    attempt.update(actor_seconds=used, actor_seconds_source=source)
                available -= attempt['actor_seconds']
            self.check_budget(record)
        self.order = list(projects)
        self.workspaces = self.output / 'webpage' / 'claude_code' / config['model']
        self.released = any(r['attempts'] for r in self.state['projects'].values())
        self.active = {}
        self.stop_reason = None
        self.last_report = -1e10
        self.persist()

    def persist(self):
        self.state['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        counts = Counter(r['status'] for r in self.state['projects'].values())
        summary = {'total': len(self.order), 'counts': dict(counts),
                   'attempted': sum(bool(r['attempts']) for r in self.state['projects'].values()),
                   'all_attempted': all(r['attempts'] for r in self.state['projects'].values()),
                   'all_finished': all(r['status'] in TERMINAL for r in self.state['projects'].values()),
                   'stop_reason': self.stop_reason,
                   'updated_at': self.state['updated_at'], 'evaluation_started': False}
        atomic_json(self.control/'state.json', self.state)
        atomic_json(self.output/'progress.json', summary)
        return summary

    def request_stop(self, reason):
        if self.stop_reason is None:
            self.stop_reason = reason
            # Signal handlers must not reenter atomic state-file writes.

    def check_budget(self, record):
        spent = math.fsum(attempt.get('actor_seconds', 0) for attempt in record['attempts'])
        remaining = max(0, math.floor(self.config['task_timeout_seconds'] - spent))
        if remaining == 0 and record['status'] not in TERMINAL:
            record['retry_blocked_reason'] = 'Actor budget exhausted (less than one second remains)'
        return remaining

    def pending(self):
        for name in self.order:
            r = self.state['projects'][name]
            if r.get('retry_blocked_reason'):
                continue
            if r['status'] in {'pending', 'interrupted'}:
                yield name
            elif r['status'] in {'infra_error', 'dependency_error'}:
                failures = sum(a.get('status') in {'infra_error', 'dependency_error'} for a in r['attempts'])
                if (failures <= self.config['max_infrastructure_retries']
                        or (self.control / f'retry-{name}').exists()):
                    yield name

    def begin(self, name, gpu):
        r = self.state['projects'][name]
        timeout = self.check_budget(r)
        if not timeout:
            return
        attempt = max((a['number'] for a in r['attempts']), default=0)+1
        directory = self.control/'attempts'/name/str(attempt)
        # A crash between mkdir and state persistence can leave an orphan directory.
        while directory.exists():
            attempt += 1
            directory = self.control/'attempts'/name/str(attempt)
        directory.mkdir(parents=True, exist_ok=False)
        workspace = self.workspaces/name
        if workspace.exists():
            # Preserve any partial code, but never let upstream's start.sh-only
            # skip rule turn an interrupted attempt into a completed result.
            workspace.rename(directory/'previous-workspace')
        workspace.mkdir(parents=True)
        trace = directory/'trace'
        trace.mkdir()
        receipt = directory/'receipt.json'
        r['status'] = 'running'
        a = {'number': attempt, 'status': 'running', 'gpu': gpu,
             'started_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
             'directory': str(directory), 'timeout_seconds': timeout}
        r['attempts'].append(a)
        self.persist()  # Durable before spawning, including on supervisor failure.
        retry = self.control / f'retry-{name}'
        retry.unlink(missing_ok=True)
        try:
            handle = self.backend.start_worker(name, gpu, workspace, trace, receipt, directory, timeout)
        except Exception as exc:
            r['status'] = a['status'] = 'infra_error'
            a['reason'] = str(exc)
            a.update(actor_seconds=0, actor_seconds_source='worker_not_started')
            self.persist()
            return
        self.active[name] = {'handle': handle, 'gpu': gpu, 'receipt': receipt,
                             'started': self.clock(), 'stopping': None, 'reason': None,
                             'timeout': timeout}

    def stop_worker(self, name, reason):
        a = self.active[name]
        if a['stopping'] is None:
            a['reason'] = reason
            a['stopping'] = self.clock()
            self.backend.terminate_worker(a['handle'])

    def finish(self, name, forced=False):
        a = self.active.pop(name)
        r = self.state['projects'][name]
        self.backend.cleanup_worker(a['handle'], forced=forced)
        result = read_receipt(a['receipt'])
        if a['reason'] == 'server_failure':
            status = 'infra_error'
        elif a['reason'] in {'allocation_deadline', 'signal', 'supervisor_failure'}:
            status = 'interrupted'
        elif a['reason'] == 'worker_watchdog':
            status = 'infra_error'
        else:
            status = result.get('status', 'infra_error')
            if status not in TERMINAL and status != 'dependency_error':
                status = 'infra_error'
        workspace = self.workspaces/name
        if status == 'success' and not (workspace/'start.sh').is_file():
            status = 'infra_error'
            result['error'] = 'Agent reported success but durable start.sh is missing'
        directory = a['receipt'].parent
        if status in TERMINAL:
            evidence = [directory / 'actor-stream.jsonl', directory / 'actor-seconds.txt',
                        directory / 'dependency-preflight.log',
                        workspace / 'results' / f'{name}.json']
            if not all(path.is_file() for path in evidence):
                status = 'infra_error'
                result['error'] = 'Incomplete saved Actor artifacts: ' + ', '.join(str(p) for p in evidence if not p.is_file())
        r['status'] = status
        end = self.clock()
        attempt = r['attempts'][-1]
        attempt['elapsed_seconds'] = end - a['started']
        used, source = account_actor_time(attempt, directory, result, a['timeout'], end)
        attempt.update(status=status, actor_seconds=used, actor_seconds_source=source,
                       reason=a['reason'] or result.get('error'),
                       upstream_status=result.get('status'),
                       worker_exit_code=a['handle']['proc'].poll())
        self.check_budget(r)
        self.persist()

    def run(self):
        try:
            while True:
                now = self.clock()
                if now >= self.deadline:
                    self.request_stop('allocation_deadline')
                ready, dead = self.backend.poll_servers(now, restart=not self.stop_reason,
                                                       active_gpus={a['gpu'] for a in self.active.values()})
                now = self.clock()
                if now >= self.deadline:
                    self.request_stop('allocation_deadline')
                for name, a in list(self.active.items()):
                    if a['handle']['proc'].poll() is not None:
                        self.finish(name)
                        continue
                    if a['gpu'] in dead:
                        self.stop_worker(name, 'server_failure')
                    if self.stop_reason:
                        self.stop_worker(name, self.stop_reason)
                    limit = a['timeout'] + self.config['worker_setup_allowance_seconds']
                    if now-a['started'] >= limit:
                        self.stop_worker(name, 'worker_watchdog')
                    expired = a['stopping'] is not None and now-a['stopping'] >= self.config['worker_cleanup_seconds']
                    if a['handle']['proc'].poll() is not None or expired:
                        self.finish(name, forced=expired)
                if not self.released and len(ready) == self.config['gpu_count']:
                    self.released = True
                    print(f"All {len(ready)} replicas ready. Launching assigned Actors.", flush=True)
                if self.released and not self.stop_reason:
                    pending = set(self.pending())
                    width = self.config['workers_per_gpu']
                    occupied = Counter(entry['gpu'] for entry in self.active.values())
                    for index, name in enumerate(self.order):
                        gpu = (index // width) % self.config['gpu_count']
                        if name in pending and gpu in ready and occupied[gpu] < width:
                            self.begin(name, gpu)
                            if name in self.active:
                                occupied[gpu] += 1
                if now-self.last_report >= 60:
                    summary = self.persist()
                    print(json.dumps(summary, ensure_ascii=False), flush=True)
                    self.last_report = now
                if not self.active:
                    if self.stop_reason or all(r['status'] in TERMINAL
                                               for r in self.state['projects'].values()):
                        break
                self.sleep(1)
        except BaseException:
            self.request_stop('supervisor_failure')
            for name in list(self.active):
                self.stop_worker(name, 'supervisor_failure')
            end = self.clock()+self.config['worker_cleanup_seconds']
            while self.active and self.clock() < end:
                for name, a in list(self.active.items()):
                    if a['handle']['proc'].poll() is not None:
                        self.finish(name)
                if self.active:
                    self.sleep(1)
            for name in list(self.active):
                self.finish(name, forced=True)
            raise
        finally:
            summary = self.persist()
        # 0 means all selected tasks reached a terminal status, NOT all succeeded.
        return 0 if summary['all_finished'] else 2
