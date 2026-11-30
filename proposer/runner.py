"""Run the independent CPU Codex bootstrap and its Actor preflight checks."""

import argparse
from collections import Counter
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
from validate import container_cli, ensure_image, mount, network_args, remove, successful_scripts, validate, validation_scripts

PROMPT = ROOT / 'bootstrap_prompt.md'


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


def verify_inputs(inputs):
    rows = json.loads((inputs / 'index.json').read_text())
    if len(rows) != 8:
        raise RuntimeError('Expected eight staged tasks')
    for row in rows:
        task = inputs / row['task']
        for path in ('original-instruction.md','actor-prompt.txt'):
            if not (task / path).is_file():
                raise FileNotFoundError(task / path)
        if not any(item.get('actor_stream') for item in row['attempts']):
            raise ValueError(f'No recorded Actor stream for {row["id"]}')
        for attempt in row['attempts']:
            for path in (attempt['actor_stream'],attempt['receipt'],*attempt['native_trajectory']):
                if path and not (inputs / path).is_file():
                    raise FileNotFoundError(inputs / path)


def codex_arguments(config):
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


def make_run(run, config, codex_args):
    run.mkdir(mode=0o700, parents=True, exist_ok=False)
    for folder in ('workspace', 'validation', 'native-session'):
        (run / folder).mkdir()
    (run / 'workspace/inputs').symlink_to('/inputs', target_is_directory=True)
    write_json(run / 'config.json', {**config, 'codex_arguments': codex_args})
    shutil.copyfile(PROMPT, run / 'bootstrap_prompt.md')


def create_proposer(cli, run, home, requests, name, config, inputs, codex_bin):
    directory = codex_bin if codex_bin.is_dir() else codex_bin.parent
    binary = directory / 'codex' if codex_bin.is_dir() else codex_bin
    binaries = mount(binary.resolve(strict=True), '/bootstrap/codex-bin/codex')
    # CLI releases ship these helpers beside the executable. Mount only the
    # release files, even if the chosen binary lives next to user configuration.
    for tool in ('codex-code-mode-host', 'codex-exec-server'):
        if (directory / tool).is_file():
            binaries.extend(mount((directory / tool).resolve(), '/bootstrap/codex-bin/' + tool))
    cmd = [*cli, 'create', '--pull=never', '--name', name, *network_args(),
           '--workdir', '/work', '--tmpfs', '/home/proposer:rw,nosuid,nodev',
           '--env', 'HOME=/home/proposer', '--env', 'CODEX_HOME=/codex-home',
           *mount(inputs, '/inputs'), *mount(ROOT / 'bin', '/bootstrap/bin'),
           *binaries, *mount(run / 'workspace', '/work', 'rw'),
           *mount(run / 'validation', '/validation'), *mount(requests, '/bootstrap-requests', 'rw'),
           *mount(home, '/codex-home', 'rw'), config['image'], 'sleep', 'infinity']
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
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
    def __init__(self, podman, run, requests, config, inputs):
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
        h = safe_path(work, 'H0')
        fixture = request.get('fixture')
        if fixture:
            fixture = safe_path(work, fixture)
            if not fixture.is_relative_to(work / 'validation'):
                raise ValueError('Fixture directory must be under /work/validation')
        self.container = 'bootstrap-val-' + uuid.uuid4().hex[:12]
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


def validation_artifacts(run: Path):
    h = run / 'workspace/H0'
    reports = sorted((run / 'validation').glob('*/result.json'))
    matching = [p for p in reports if same_library(h, p.parent / 'h-snapshot')]
    skills = h / 'capabilities'
    coverage = {script: [] for script in validation_scripts(skills)}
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
            target = skills / script
            if not target.is_file() or not target.resolve().is_relative_to(skills.resolve()):
                continue
            coverage[script].append(str(path.relative_to(run)))
    return {'H0': (h / 'orchestrator.md').is_file() and skills.is_dir(),
            'bootstrap_report': (run / 'workspace/bootstrap_report.md').is_file(),
            'validation_reports': [str(p.relative_to(run)) for p in reports],
            'matching_validation_reports': [str(p.relative_to(run)) for p in matching],
            'successful_preflight': preflight, 'script_coverage': coverage,
            'untested_scripts': [script for script, reports in coverage.items() if not reports],
            'script_validation': all(coverage.values()) if coverage else None}


def artifacts_passed(artifacts):
    return (all(artifacts[k] for k in ('H0', 'bootstrap_report', 'successful_preflight'))
            and all(artifacts['script_coverage'].values()) and artifacts['script_validation'] is not False)


def verified_library(run: Path) -> bool:
    receipt = run / 'run-result.json'
    return (receipt.is_file() and json.loads(receipt.read_text()).get('status') == 'completed'
            and artifacts_passed(validation_artifacts(run)))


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


def execute(podman, run, home, name, key, config, inputs, requests):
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
    bridge = ValidationBridge(podman, run, requests, config, inputs)
    bridge.thread.start()
    launched = time.monotonic()
    timed_out = False
    try:
        with (run/'bootstrap_prompt.md').open('rb') as prompt:
            argv = [*exec_args,'/bootstrap/codex-bin/codex',*codex_arguments(config)]
            process = subprocess.Popen(argv,stdin=prompt,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)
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
    saved = validation_artifacts(run)
    if timed_out:
        status = 'timeout'
    elif code:
        status = 'failed'
    elif artifacts_passed(saved):
        status = 'completed'
    else:
        status = 'incomplete'
    return {'status':status,'exit_code':code,'wall_seconds':round(time.monotonic()-launched,3),
            **summarize_usage(run/'trajectory.jsonl'),'artifacts':saved}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True, help='Resolved Proposer configuration JSON')
    parser.add_argument('--inputs', type=Path, required=True, help='Directory produced by stage_inputs.py')
    parser.add_argument('--output', type=Path, required=True, help='New run directory')
    parser.add_argument('--codex-bin', type=Path, help='Standalone Codex CLI executable or release bin directory')
    parser.add_argument('--image-archive', type=Path, help='Load the configured image from this archive if absent')
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    key_env = config['api_key_environment_variable']
    key = os.environ.get(key_env, '').strip()
    if not key:
        parser.error('Set the independent Proposer key in ' + key_env)
    codex = args.codex_bin or os.getenv('CODEX_BIN')
    if not codex:
        parser.error('Set --codex-bin or CODEX_BIN to the standalone release executable or directory')
    inputs = args.inputs.resolve()
    run = args.output.resolve()
    if run.is_relative_to(inputs):
        parser.error('Run output must be outside staged inputs')
    verify_inputs(inputs)
    cli = container_cli()
    ensure_image(cli, config['image'], args.image_archive)
    make_run(run, config, codex_arguments(config))
    name = 'bootstrap-proposer-' + uuid.uuid4().hex[:12]
    print(f'Bootstrap run: {run}', flush=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='bootstrap-codex-') as temp:
        home = Path(temp) / 'codex-home'
        requests = Path(temp) / 'requests'
        home.mkdir(mode=0o700)
        requests.mkdir(mode=0o700)
        try:
            create_proposer(cli, run, home, requests, name, config, inputs, Path(codex).resolve())
            result = execute(cli, run, home, name, key, config, inputs, requests)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            result = {'status': 'runner_error', 'error': str(exc).replace(key, '[redacted]')}
        finally:
            remove(cli, name)
    result['total_wall_seconds'] = round(time.monotonic() - started, 3)
    write_json(run / 'run-result.json', result)
    print(f'{result["status"]}: {run / "run-result.json"}', flush=True)
    return 0 if result['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
