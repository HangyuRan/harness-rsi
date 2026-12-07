"""Prepare and run an independent CPU Codex Proposer and its Actor validation bridge."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import sys
import uuid
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / 'harness'))
from validate import container_cli, ensure_image, mount, network_args, remove, successful_scripts, validate, validation_inventory

@dataclass(frozen=True)
class Layout:
    prompt: str
    harness: str
    report: str


LAYOUTS = {
    'bootstrap': Layout('bootstrap_prompt.md', 'H0', 'bootstrap_report.md'),
    'evolution': Layout('evolution_prompt.md', 'H', 'evolution_report.md'),
}


API_PROBE = """import json, os, sys, urllib.error, urllib.request
base, model, effort, tier = sys.argv[1:]
key = os.environ['OPENAI_API_KEY']
body = {'model':model, 'input':'Reply with OK.', 'reasoning':{'effort':effort},
        'service_tier':tier, 'max_output_tokens':96, 'store':False}
req = urllib.request.Request(base+'/responses',data=json.dumps(body).encode(),
      headers={'Content-Type':'application/json','Authorization':'Bearer '+key})
try:
    with urllib.request.urlopen(req, timeout=45) as res:
        value = json.load(res)
    result = {k:value[k] for k in ('id','status','model','service_tier','usage','error') if k in value}
    ok = value.get('status') in ('completed','incomplete') and value.get('service_tier') in (None,'default','standard')
except urllib.error.HTTPError as exc:
    result = {'http_status':exc.code,'details':exc.read().decode(errors='replace')}
    ok = False
except Exception as exc:
    result = {'error':str(exc)}
    ok = False
print(json.dumps(result).replace(key,'[redacted]'))
sys.exit(0 if ok else 1)
"""


def write_json(path, value):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write('\n')
    Path(stream.name).replace(path)


def verify_experience(inputs, *, round_record=False):
    rows = json.loads((inputs / 'index.json').read_text())
    ids = [row['id'] for row in rows]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError(f'Expected a nonempty index of distinct tasks in {inputs}')
    if round_record:
        roster = json.loads((inputs / 'run-record.json').read_text())
        if ids != [row['id'] for row in roster]:
            raise ValueError(f'Task order differs between index and run-record in {inputs}')

    # Check just the indexed paths. Directory entries avoid stat-ing large
    # archived data files individually on the shared filesystem.
    entries = {}

    def require(relative, *, directory=False):
        path = Path(relative)
        if path.is_absolute() or '..' in path.parts or not path.parts:
            raise ValueError(f'Expected a relative experience path in {inputs}: {relative}')
        parent = inputs
        for name in path.parts:
            if parent not in entries:
                with os.scandir(parent) as listing:
                    entries[parent] = {entry.name: entry for entry in listing}
            entry = entries[parent].get(name)
            if entry is None:
                raise FileNotFoundError(inputs / path)
            parent = parent / name
            if entry.is_symlink():
                parent = safe_path(inputs, parent.relative_to(inputs))
        if not (entry.is_dir() if directory else entry.is_file()):
            raise FileNotFoundError(inputs / path)

    for row in rows:
        task = Path(row['task'])
        for name in ('original-instruction.md', 'actor-prompt.txt'):
            require(task / name)
        if 'verification' in row:
            require(row['verification'], directory=True)
        if 'activity' in row:
            require(row['activity'])
        if round_record:
            for field in ('reference_images', 'provided_resources', 'generated_workspace'):
                require(row[field], directory=True)
        if not any(item.get('actor_stream') for item in row['attempts']):
            raise ValueError(f'No recorded Actor stream for {row["id"]}')
        for attempt in row['attempts']:
            if round_record:
                require(attempt['directory'], directory=True)
                for field in ('temporary_artifacts', 'file_history'):
                    if attempt.get(field):
                        require(attempt[field], directory=True)
            # A failed early attempt can legitimately be missing some records.
            for path in (attempt['actor_stream'], attempt['receipt'], *attempt['native_trajectory']):
                if path:
                    require(path)


def verify_inputs(inputs, mode='bootstrap'):
    if mode == 'bootstrap':
        verify_experience(inputs)
        return
    for name in ('contract.schema.json', 'current_h/orchestrator.md', 'new_experience/run-record.json'):
        if not (inputs / name).is_file():
            raise FileNotFoundError(inputs / name)
    if not (inputs / 'current_h/capabilities').is_dir():
        raise FileNotFoundError(inputs / 'current_h/capabilities')
    verify_experience(inputs / 'new_experience', round_record=True)
    memory = inputs / 'memory'
    index = json.loads((memory / 'index.json').read_text())
    for entry in index['rounds']:
        directory = safe_path(memory, entry['directory'])
        if safe_path(memory, entry['index']) != directory / 'index.json':
            raise ValueError(f'Unexpected experience index for {directory}')
        if safe_path(memory, entry['run_record']) != directory / 'run-record.json':
            raise ValueError(f'Unexpected run record for {directory}')
        verify_experience(directory, round_record=True)
        if entry.get('report') and not safe_path(memory, entry['report']).is_file():
            raise FileNotFoundError(memory / entry['report'])
    for item in index['reports']:
        if not safe_path(memory, item['path']).is_file():
            raise FileNotFoundError(memory / item['path'])


def codex_arguments(config):
    # Both modes use the Responses provider and Codex settings from the formal Bootstrap.
    provider = {
        'name': 'Bootstrap OpenAI',
        'base_url': config['codex_responses_endpoint'],
        'env_key': 'OPENAI_API_KEY',
        'wire_api': 'responses',
    }
    provider_config = '{' + ','.join(f'{k}={json.dumps(v)}' for k,v in provider.items()) + '}'
    return [
        'exec', '--strict-config', '--ignore-user-config', '--ignore-rules',
        '--skip-git-repo-check', '--dangerously-bypass-approvals-and-sandbox',
        '--json', '--color', 'never', '-C', '/work',
        '-m', config['model'],
        '-c', 'model_provider="bootstrap"',
        '-c', f'model_providers.bootstrap={provider_config}',
        '-c', 'model_reasoning_effort=' + json.dumps(config['reasoning_effort']),
        '-c', 'service_tier=' + json.dumps(config['responses_service_tier']),
        '-c', 'project_doc_max_bytes=0',
        '-c', 'shell_environment_policy.inherit="none"',
        '-c', 'shell_environment_policy.set={PATH="/bootstrap/bin:/usr/local/bin:/usr/bin:/bin",HOME="/home/proposer"}',
        '-o', '/work/proposer-final-message.md',
        '-',
    ]


def launch_plan(cli, inputs, run, config, mode, codex_bin, image_archive):
    layout = LAYOUTS[mode]
    name = f'{mode}-proposer-' + uuid.uuid4().hex[:12]
    mounts = []

    def bind(source, target, access='ro'):
        mounts.append({'source': str(source), 'target': target, 'mode': access})

    bind(inputs, '/inputs')
    bind(ROOT / 'bin', '/bootstrap/bin')
    directory = codex_bin if codex_bin.is_dir() else codex_bin.parent
    binary = directory / 'codex' if codex_bin.is_dir() else codex_bin
    bind(binary.resolve(strict=True), '/bootstrap/codex-bin/codex')
    # A CLI release can live alongside personal files. Bind only its executables.
    for helper in ('codex-code-mode-host', 'codex-exec-server'):
        if (directory / helper).is_file():
            bind((directory / helper).resolve(), '/bootstrap/codex-bin/' + helper)
    bind(run / 'workspace', '/work', 'rw')
    bind(run / 'validation', '/validation')
    bind(run / 'runtime/requests', '/bootstrap-requests', 'rw')
    bind(run / 'runtime/codex-home', '/codex-home', 'rw')
    volumes = [arg for m in mounts for arg in mount(m['source'], m['target'], m['mode'])]
    create = [*cli, 'create', '--pull=never', '--name', name, *network_args(),
              '--workdir', '/work', '--tmpfs', '/home/proposer:rw,nosuid,nodev',
              '--env', 'HOME=/home/proposer', '--env', 'CODEX_HOME=/codex-home',
              *volumes, config['image'], 'sleep', 'infinity']
    exec_prefix = [*cli, 'exec', '-i', '--env', 'OPENAI_API_KEY', '-w', '/work', name]
    return {'mode': mode, 'name': name, 'container_cli': cli, 'inputs': str(inputs),
            'image_archive': str(image_archive.resolve()) if image_archive else None,
            'mounts': mounts, 'container_create': create,
            'codex_exec': [*exec_prefix, '/bootstrap/codex-bin/codex', *config['codex_arguments']],
            'prompt_stdin': str(run / layout.prompt),
            'harness_output': str(run / 'workspace' / layout.harness),
            'report_output': str(run / 'workspace' / layout.report),
            'trajectory': str(run / 'trajectory.jsonl'), 'validation_results': str(run / 'validation')}


def prepare_run(run, inputs, config, mode, codex, image_archive):
    verify_inputs(inputs, mode)
    config = dict(config, codex_arguments=codex_arguments(config))
    plan = launch_plan(container_cli(), inputs, run, config, mode, codex, image_archive)
    layout = LAYOUTS[mode]
    run.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='prepare-', dir=run.parent) as temp:
        stage = Path(temp) / 'run'
        stage.mkdir(mode=0o700)
        for folder in ('workspace', 'validation', 'native-session', 'runtime/codex-home', 'runtime/requests'):
            (stage / folder).mkdir(parents=True, mode=0o700)
        work = stage / 'workspace'
        if mode == 'bootstrap':
            (work / 'inputs').symlink_to('/inputs', target_is_directory=True)
        else:
            for folder in ('analysis', 'validation'):
                (work / folder).mkdir()
            shutil.copytree(inputs / 'current_h', work / layout.harness, symlinks=True)
        shutil.copyfile(ROOT / layout.prompt, stage / layout.prompt)
        write_json(stage / 'config.json', config)
        write_json(stage / 'launch.json', plan)
        stage.rename(run)
    return plan


def create_proposer(plan, run):
    cli, name = plan['container_cli'], plan['name']
    subprocess.run(plan['container_create'], check=True, stdout=subprocess.DEVNULL)
    subprocess.run([*cli, 'start', name], check=True, stdout=subprocess.DEVNULL)
    version = subprocess.check_output([*cli, 'exec', name, '/bootstrap/codex-bin/codex', '--version'],
                                      text=True, timeout=30).strip()
    (run / 'codex-version.txt').write_text(version + '\n')


def safe_path(base, name):
    relative = Path(name)
    path = (base / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(base.resolve()):
        raise ValueError(f'Path must remain in {base.name}: {name}')
    return path


class ValidationBridge:
    def __init__(self, podman, run, requests, config, inputs, mode='bootstrap'):
        self.mode = mode
        self.podman = podman
        self.run = run
        self.requests = requests
        self.config = config
        self.inputs = inputs
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.container = None

    def watch(self):
        while not self.stop.is_set():
            for request in sorted(self.requests.glob('*.json')):
                if self.stop.is_set():
                    break
                if not re.fullmatch(r'[0-9a-f]{32}', request.stem) or request.is_symlink():
                    continue
                directory = self.run / 'validation' / request.stem
                if directory.exists():
                    continue
                directory.mkdir()
                try:
                    data = json.loads(request.read_text())
                    write_json(directory / 'request.json', data)
                    value = self.validate(directory, data)
                except Exception as exc:
                    value = {'status': 'error', 'error': str(exc)}
                write_json(directory / 'result.json', value)
            self.stop.wait(.4)

    def validate(self, directory, request):
        work = self.run / 'workspace'
        h = safe_path(work, LAYOUTS[self.mode].harness)
        fixture = request.get('fixture')
        if fixture:
            fixture = safe_path(work, fixture)
            if not fixture.is_relative_to(work / 'validation'):
                raise ValueError('Fixture directory must be under /work/validation')
        self.container = f'{self.mode}-val-' + uuid.uuid4().hex[:12]
        try:
            return validate(self.podman, self.config, h, directory, fixture, request.get('script'),
                            self.inputs, self.container)
        finally:
            self.container = None

    def close(self):
        self.stop.set()
        if self.container:
            remove(self.podman,self.container)
        self.thread.join(timeout=30)


def capture(stream, target, secret):
    with target.open('wb') as output:
        for line in iter(stream.readline,b''):
            output.write(line.replace(secret,b'[redacted]'))
            output.flush()


def summarize_usage(path):
    usage = Counter()
    costs = []
    events = 0
    for line in path.read_bytes().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get('type')!='turn.completed':
            continue
        events += 1
        values = event.get('usage',{})
        usage.update({k:v for k,v in values.items() if isinstance(v,int) and k.endswith('_tokens')})
        cost = event.get('cost_usd', values.get('cost_usd'))
        if isinstance(cost,(int,float)):
            costs.append(cost)
    return {'reported_usage':dict(usage), 'completed_usage_events':events,
            'reported_api_cost_usd':sum(costs) if costs else None}


def same_library(h, snapshot):
    if not h.is_dir() or not snapshot.is_dir():
        return False
    # Compare the saved files themselves. A run may validate several different revisions.
    def entries(root):
        return {p.relative_to(root): p.lstat().st_mode for p in root.rglob('*')}

    files = entries(h)
    if files != entries(snapshot):
        return False
    for relative, mode in files.items():
        left, right = h / relative, snapshot / relative
        if stat.S_ISREG(mode):
            if left.read_bytes() != right.read_bytes():
                return False
        elif stat.S_ISLNK(mode):
            if left.readlink() != right.readlink():
                return False
        elif not stat.S_ISDIR(mode):
            return False
    return True


def validation_artifacts(run: Path, mode='bootstrap'):
    layout = LAYOUTS[mode]
    h = run / 'workspace' / layout.harness
    reports = sorted((run / 'validation').glob('*/result.json'))
    matching = [p for p in reports if same_library(h, p.parent / 'h-snapshot')]
    skills = h / 'capabilities'
    error = None
    try:
        inventory = validation_inventory(h)
    except (OSError, ValueError) as exc:
        inventory, error = {}, str(exc)
    coverage = {script: [] for script in sorted(inventory)}
    preflight = False
    for path in matching:
        result = json.loads(path.read_text())
        if result.get('status') != 'passed' or result.get('preflight_exit_code') != 0:
            continue
        preflight = True
        log = path.with_name('executions.jsonl')
        if result.get('execution_exit_code') != 0 or not log.is_file():
            continue
        for script in coverage.keys() & successful_scripts(log):
            root, target = inventory[script]
            if not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
                continue
            coverage[script].append(str(path.relative_to(run)))
    return {**({'validation_error': error} if error else {}),
            layout.harness: not error and (h / 'orchestrator.md').is_file() and skills.is_dir(),
            Path(layout.report).stem: (run / 'workspace' / layout.report).is_file(),
            'validation_reports': [str(p.relative_to(run)) for p in reports],
            'matching_validation_reports': [str(p.relative_to(run)) for p in matching],
            'successful_preflight': preflight, 'script_coverage': coverage,
            'untested_scripts': [script for script, reports in coverage.items() if not reports],
            'script_validation': all(coverage.values()) if coverage else None}


def artifacts_passed(artifacts, mode='bootstrap'):
    layout = LAYOUTS[mode]
    return (all(artifacts[k] for k in (layout.harness, Path(layout.report).stem, 'successful_preflight'))
            and all(artifacts['script_coverage'].values()) and artifacts['script_validation'] is not False)


def verified_library(run: Path, mode='bootstrap') -> bool:
    receipt = run / 'run-result.json'
    return (receipt.is_file() and json.loads(receipt.read_text()).get('status') == 'completed'
            and artifacts_passed(validation_artifacts(run, mode), mode))


def start_responses_forwarder(podman, name, config):
    endpoint = urlsplit(config['codex_responses_endpoint'])
    if endpoint.hostname != '127.0.0.1' or endpoint.path != '/v1' or endpoint.scheme != 'http':
        raise ValueError('codex_responses_endpoint must use the container loopback URL http://127.0.0.1:<port>/v1')
    port = str(endpoint.port)
    subprocess.run([*podman, 'exec', '-d', name, 'python', '-u', '/bootstrap/bin/standard_responses.py',
                    config['base_url'], port, config['responses_service_tier']], check=True)
    check = """import sys,time,urllib.request
for attempt in range(15):
    try:
        with urllib.request.urlopen('http://127.0.0.1:'+sys.argv[1]+'/ready',timeout=2) as result:
            sys.exit(0 if result.status == 204 else 1)
    except OSError:
        time.sleep(.3)
sys.exit(1)
"""
    subprocess.run([*podman, 'exec', name, 'python', '-c', check, port], check=True, timeout=20)


def execute(plan, run, key, config):
    podman, name, mode = plan['container_cli'], plan['name'], plan['mode']
    home, requests = run / 'runtime/codex-home', run / 'runtime/requests'
    secret = key.encode()
    env = dict(os.environ, OPENAI_API_KEY=key)
    exec_args = [*podman,'exec','-i','--env','OPENAI_API_KEY','-w','/work',name]
    probe = subprocess.run([*exec_args, 'python', '-c', API_PROBE, config['base_url'], config['model'],
                            config['reasoning_effort'], config['responses_service_tier']],
                           capture_output=True, env=env, timeout=60)
    (run / 'api-probe.json').write_bytes(probe.stdout.replace(secret, b'[redacted]'))
    if probe.returncode:
        (run / 'api-probe.stderr').write_bytes(probe.stderr.replace(secret, b'[redacted]'))
        return {'status': 'api_probe_failed', 'exit_code': probe.returncode}
    start_responses_forwarder(podman, name, config)
    print('OpenAI API probe passed. Starting codex exec.', flush=True)
    bridge = ValidationBridge(podman, run, requests, config, Path(plan['inputs']), mode)
    bridge.thread.start()
    launched = time.monotonic()
    timed_out = False
    try:
        with Path(plan['prompt_stdin']).open('rb') as prompt:
            process = subprocess.Popen(plan['codex_exec'],stdin=prompt,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)
            streams = [threading.Thread(target=capture,args=(io,run/name,secret)) for io,name in (
                (process.stdout,'trajectory.jsonl'),(process.stderr,'proposer.stderr.log'))]
            for stream in streams:
                stream.start()
            try:
                code = process.wait(timeout=config['time_budget_seconds'])
            except subprocess.TimeoutExpired:
                timed_out = True
                remove(podman,name)
                code = process.wait()
            for stream in streams:
                stream.join()
    finally:
        bridge.close()
    sessions = home / 'sessions'
    for document in sessions.rglob('*.jsonl'):
        if document.is_symlink() or not document.resolve().is_relative_to(home.resolve()):
            continue
        dst = run / 'native-session' / document.relative_to(sessions)
        dst.parent.mkdir(parents=True,exist_ok=True)
        dst.write_bytes(document.read_bytes().replace(secret,b'[redacted]'))
    saved = validation_artifacts(run, mode)
    if timed_out:
        status = 'timeout'
    elif code:
        status = 'failed'
    elif artifacts_passed(saved, mode):
        status = 'completed'
    else:
        status = 'incomplete'
    return {'status':status,'exit_code':code,'wall_seconds':round(time.monotonic()-launched,3),
            **summarize_usage(run/'trajectory.jsonl'),'artifacts':saved}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True, help='Resolved Proposer configuration JSON')
    parser.add_argument('--inputs', type=Path, required=True, help='Staged input tree for the selected mode')
    parser.add_argument('--output', type=Path, required=True, help='New or reviewed run directory')
    parser.add_argument('--codex-bin', type=Path, help='Standalone Codex CLI executable or release bin directory')
    parser.add_argument('--image-archive', type=Path, help='Load the configured image from this archive if absent')
    parser.add_argument('--mode', choices=LAYOUTS, default='bootstrap')
    parser.add_argument('--prepare-only', action='store_true', help='Create or inspect the workspace without inference')
    args = parser.parse_args()
    inputs, run = args.inputs.resolve(), args.output.resolve()
    if run.is_relative_to(inputs):
        parser.error('Run output must be outside staged inputs')
    if run.exists():
        manifest = run / 'launch.json'
        if not manifest.is_file():
            parser.error(f'Existing run has no prepared launch manifest: {run}')
        plan = json.loads(manifest.read_text())
        if plan['inputs'] != str(inputs) or plan['mode'] != args.mode:
            parser.error(f'Prepared inputs or mode differ at {run}')
    else:
        binary = args.codex_bin or os.getenv('CODEX_BIN')
        if not binary:
            parser.error('Set --codex-bin or CODEX_BIN to the standalone release executable or directory')
        config = json.loads(args.config.read_text())
        if not args.prepare_only and not os.environ.get(config['api_key_environment_variable'], '').strip():
            parser.error('Set the independent Proposer key in ' + config['api_key_environment_variable'])
        plan = prepare_run(run, inputs, config, args.mode, Path(binary).resolve(), args.image_archive)
    if (run / 'run-result.json').exists() or (run / 'started.json').exists():
        parser.error(f'Run already launched: {run}')
    if args.prepare_only:
        print(f'Prepared {args.mode} workspace: {run}')
        return 0

    config = json.loads((run / 'config.json').read_text())
    key_env = config['api_key_environment_variable']
    key = os.environ.get(key_env, '').strip()
    if not key:
        parser.error('Set the independent Proposer key in ' + key_env)
    cli, name = plan['container_cli'], plan['name']
    ensure_image(cli, config['image'], plan['image_archive'])
    # Claim a reviewed workspace exactly once, including direct runner invocations.
    with (run / 'started.json').open('x') as started_file:
        json.dump({'started_unix': time.time()}, started_file)
    print(f'Starting {args.mode} run: {run}', flush=True)
    started = time.monotonic()
    try:
        create_proposer(plan, run)
        result = execute(plan, run, key, config)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {'status': 'runner_error', 'error': str(exc).replace(key, '[redacted]')}
    finally:
        remove(cli, name)
        shutil.rmtree(run / 'runtime')
    result['total_wall_seconds'] = round(time.monotonic() - started, 3)
    write_json(run / 'run-result.json', result)
    print(f'{result["status"]}: {run / "run-result.json"}', flush=True)
    return 0 if result['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
