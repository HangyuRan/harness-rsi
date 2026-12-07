"""Validate an H in a fresh CPU Actor container with the rollout's dependency preflight."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = ROOT / 'actor/local_qwen38/portable_l1/h_dependencies.py'


def container_cli():
    engine = os.getenv('V2W_CONTAINER_ENGINE', 'podman')
    if engine not in {'podman', 'docker'}:
        raise ValueError('V2W_CONTAINER_ENGINE must be podman or docker')
    cmd = [os.getenv('V2W_CONTAINER_BIN', engine)]
    if engine == 'podman':
        for option, variable in [('--root', 'V2W_PODMAN_ROOT'), ('--runroot', 'V2W_PODMAN_RUNROOT')]:
            if os.getenv(variable):
                cmd.extend([option, os.environ[variable]])
        if os.getenv('V2W_PODMAN_ROOT') or os.getenv('V2W_PODMAN_STORAGE_DRIVER'):
            cmd.extend(['--storage-driver', os.getenv('V2W_PODMAN_STORAGE_DRIVER', 'vfs')])
    return cmd


def network_args():
    return ['--network', 'slirp4netns'] if os.getenv('V2W_CONTAINER_ENGINE', 'podman') == 'podman' else []


def ensure_image(cli, image, archive):
    exists = subprocess.run([*cli, 'image', 'inspect', image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if exists.returncode:
        if not archive:
            raise RuntimeError(f'Load {image} in the configured container engine or pass --image-archive')
        subprocess.run([*cli, 'load', '-i', str(archive)], check=True)


def mount(source, target, mode='ro'):
    return ['--volume', f'{source}:{target}:{mode}']


def remove(cli, name):
    subprocess.run([*cli, 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=30, check=False)


def resolve_inside(path, root):
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f'{path} is missing or has a broken symlink') from exc
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f'{path} must resolve inside {root}')
    return resolved


def hook_sources(h):
    sources = {}
    for name, is_dir in [('settings.json', False), ('hooks', True)]:
        path = h / name
        if not path.exists() and not path.is_symlink():
            continue
        source = resolve_inside(path, h)
        if not (source.is_dir() if is_dir else source.is_file()):
            raise ValueError(f'{path} must be a {"directory" if is_dir else "file"}')
        sources[name] = source
    return sources


# One literal invocation, with optional shell quoting. Reject expansions, shell
# operators and inline interpreter code so the program can be resolved on the host.
_INTERPRETER = re.compile(r'(?:/(?:usr/(?:local/)?)?bin/)?'
                          r'(python(?:[23](?:\.\d+)?)?|sh|bash|dash|zsh|ksh|node(?:js)?|ruby|perl|php|lua|Rscript)')
_SCRIPT_SUFFIXES = {'.py', '.pyw', '.sh', '.bash', '.zsh', '.ksh', '.js', '.cjs', '.mjs',
                    '.ts', '.cts', '.mts', '.rb', '.pl', '.php', '.lua', '.r', '.awk'}


def hook_program(command, h):
    if not isinstance(command, str) or re.search(r'[\x00\r\n`$;&|<>()*?\[\]{}!#~\\]', command):
        raise ValueError('command must be a literal invocation of a mounted script')
    args = shlex.split(command)
    interpreter = _INTERPRETER.fullmatch(args[0]) if args else None
    if interpreter:
        args.pop(0)
        name = interpreter[1]
        while args and ((name.startswith('python') and re.fullmatch('-[uBEOIS]+', args[0]))
                        or (name.endswith('sh') and re.fullmatch('-[eux]+', args[0]))):
            args.pop(0)
        if args[:1] == ['--']:
            args.pop(0)
    if not args:
        raise ValueError('command requires a mounted script')

    def mounted_file(arg):
        for prefix, directory, key in [('/workspace/.claude/hooks/', 'hooks', 'hooks/'),
                                       ('/workspace/.claude/skills/', 'capabilities', '')]:
            if arg.startswith(prefix):
                rel = arg[len(prefix):]
                parts = rel.split('/')
                if any(part in ('', '.', '..') for part in parts) or (not key and len(parts) < 2):
                    raise ValueError(f'invalid mounted script path {arg!r}')
                root = h / directory
                resolve_inside(root, h)
                path = root / rel
                if not resolve_inside(path, root).is_file():
                    raise ValueError(f'{arg} must name a file')
                return key + rel, (root, path)
        raise ValueError(f'{arg!r} must name a script under /workspace/.claude/hooks/ or /workspace/.claude/skills/')

    program = mounted_file(args[0])
    for arg in args[1:]:
        value = arg.split('=', 1)[-1] if arg.startswith('-') else arg
        if value.startswith('/workspace/.claude/') or Path(value).suffix.lower() in _SCRIPT_SUFFIXES:
            mounted_file(value)
    return program


def settings_programs(h, settings):
    def fields(obj, required, optional=()):
        if not isinstance(obj, dict) or not set(required) <= obj.keys() <= set(required) | set(optional):
            raise ValueError(f'expected fields {required} with optional fields {optional}')

    try:
        data = json.loads(settings.read_text())
        fields(data, ['hooks'])
        events = ['PreToolUse', 'PostToolUse', 'Stop', 'UserPromptSubmit']
        fields(data['hooks'], [], events)
        for event, groups in data['hooks'].items():
            if not isinstance(groups, list):
                raise ValueError(f'{event} requires a list of matcher entries')
            for group in groups:
                fields(group, ['hooks'], ['matcher'])
                if not isinstance(group.get('matcher', ''), str):
                    raise ValueError('matcher must be a string')
                if not isinstance(group['hooks'], list) or not group['hooks']:
                    raise ValueError('matcher hooks must be a nonempty list')
                for leaf in group['hooks']:
                    fields(leaf, ['type', 'command', 'timeout'])
                    if leaf['type'] != 'command':
                        raise ValueError('only command hooks are supported')
                    timeout = leaf['timeout']
                    if type(timeout) is not int or not 1 <= timeout <= 60:
                        raise ValueError('timeout must be an integer from 1 to 60')
                    yield hook_program(leaf['command'], h)
    except ValueError as exc:
        raise ValueError(f'settings.json: {exc}') from exc


def validation_inventory(h):
    sources = hook_sources(h)
    programs = dict(settings_programs(h, sources['settings.json'])) if 'settings.json' in sources else {}

    def add(root, path, prefix=''):
        key = prefix + path.relative_to(root).as_posix()
        if key in programs and programs[key] != (root, path):
            raise ValueError(f'ambiguous coverage key {key} in hooks and capabilities')
        programs[key] = (root, path)

    def scan(directory, root, prefix=''):
        for path in directory.rglob('*'):
            if prefix and path.is_symlink():
                target = resolve_inside(path, root)
                if path.readlink().is_absolute() or path.parent.resolve().is_relative_to(target):
                    raise ValueError(f'{path} must use a relative, non-cyclic symlink inside its mount')
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            if path.suffix.lower() in _SCRIPT_SUFFIXES or path.stat().st_mode & 0o111:
                add(root, path, prefix)
            else:
                with path.open('rb') as stream:
                    if stream.read(2) == b'#!':
                        add(root, path, prefix)

    skills = h / 'capabilities'
    for cap in skills.glob('*'):
        if not cap.is_dir():
            continue
        contract = cap / 'contract.json'
        if contract.is_file():
            for interface in json.loads(contract.read_text()).get('interfaces', []):
                add(skills, cap / interface['entrypoint'])
        scan(cap / 'scripts', skills)
    if 'hooks' in sources:
        scan(h / 'hooks', h / 'hooks', 'hooks/')
        for key in programs:
            if key.startswith('hooks/') and (h / key).is_file() and (skills / key).is_file():
                raise ValueError(f'ambiguous coverage key {key} in hooks and capabilities')
    return programs


def validation_scripts(h):
    return sorted(validation_inventory(h))


def successful_scripts(log):
    scripts = set()
    if log.is_file():
        for line in log.read_text().splitlines():
            entry = json.loads(line)
            if entry['exit_code'] == 0:
                scripts.update(entry['scripts'])
    return scripts


def clocked_fixture(start, argv, budget, log):
    # The caller sets the container working directory to /workspace. Publish
    # the clock in the same exec as the fixture, after dependency preparation.
    launcher = ('mkdir -p .runtime\n'
                'printf "%s\\n" "$1" > .runtime/task_clock.json\n'
                'shift\n'
                'exec "$@"')
    deadline = time.monotonic() + budget
    started = time.time()
    clock = {'start_timestamp': started, 'deadline_timestamp': started + budget,
             'time_budget_seconds': budget}
    with subprocess.Popen([*start, 'sh', '-ec', launcher, 'task-clock', json.dumps(clock), *argv],
                          stdout=log, stderr=subprocess.STDOUT) as process:
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            raise
    return process


def validate(cli, config, h, output, fixture=None, script=None, inputs=None, name=None):
    if not (h / 'orchestrator.md').is_file() or not (h / 'capabilities').is_dir():
        raise ValueError(f'H requires orchestrator.md and capabilities/: {h}')
    snapshot = output / 'h-snapshot'
    if output.resolve().is_relative_to(h.resolve()):
        raise ValueError('Validation output must be outside H')
    shutil.copytree(h, snapshot, symlinks=True)
    # These two paths become host bind sources. Keep them inside the recorded library.
    for item in ('orchestrator.md', 'capabilities'):
        if not (snapshot / item).resolve().is_relative_to(snapshot.resolve()):
            raise ValueError(f'{item} must resolve inside H')
    programs = validation_scripts(snapshot)
    sources = hook_sources(snapshot)
    if script:
        relative = Path(script)
        if not fixture or relative.is_absolute() or '..' in relative.parts or not (fixture / relative).is_file():
            raise ValueError('--script must name a file inside --fixture')
    workspace = output / 'workspace'
    if fixture:
        if output.resolve().is_relative_to(fixture.resolve()):
            raise ValueError('Validation output must be outside the fixture')
        shutil.copytree(fixture, workspace, symlinks=True)
    else:
        workspace.mkdir()
    cache = os.getenv('V2W_H_PIP_CACHE')
    mounts = [*mount(workspace, '/workspace', 'rw'),
              *mount(PREFLIGHT.with_name('runtime-claude.md'), '/root/.claude/CLAUDE.md'),
              *mount(snapshot / 'orchestrator.md', '/workspace/CLAUDE.md'),
              *mount(snapshot / 'capabilities', '/workspace/.claude/skills'),
              *mount(PREFLIGHT, '/bootstrap/h_dependencies.py')]
    if 'settings.json' in sources:
        mounts.extend(mount(sources['settings.json'], '/root/.claude/settings.json'))
    if 'hooks' in sources:
        mounts.extend(mount(sources['hooks'], '/workspace/.claude/hooks'))
    # Only fixture execution uses the observing launchers.
    if script:
        evidence = output / 'executions.jsonl'
        evidence.touch(exist_ok=False)
        mounts.extend(mount(Path(__file__).resolve().with_name('fixture_tools'), '/bootstrap/fixture-tools'))
        mounts.extend(mount(evidence, '/bootstrap/executions.jsonl', 'rw'))
    if cache:
        cache = Path(cache).resolve()
        cache.mkdir(parents=True, exist_ok=True)
        mounts.extend(mount(cache, '/var/cache/v2w-h-pip', 'rw'))
    if inputs:
        mounts.extend(mount(inputs, '/inputs'))
    image = config['image']
    name = name or ('h-validate-' + uuid.uuid4().hex[:12])
    preflight_seconds = runpy.run_path(str(PREFLIGHT))['TIMEOUT_SECONDS']
    cmd = [*cli, 'create', '--pull=never', '--name', name, *network_args(), '--workdir', '/workspace',
           '--env', 'PLAYWRIGHT_MCP_SANDBOX=false', *mounts, image, 'sleep', 'infinity']
    status = {'status': 'error', 'image': image, 'preflight_exit_code': None, 'execution_exit_code': None}
    started = time.monotonic()
    try:
        with (output / 'container.log').open('wb') as log:
            subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
            subprocess.run([*cli, 'start', name], stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
        start = [*cli, 'exec', '-w', '/workspace', name]
        with (output / 'preflight.log').open('wb') as log:
            dep = subprocess.run([*start, 'timeout', '--kill-after=2s', f'{preflight_seconds - 2}s',
                                  'python', '-u', '/bootstrap/h_dependencies.py'], stdout=log,
                                 stderr=subprocess.STDOUT, timeout=preflight_seconds + 15)
        status['preflight_exit_code'] = dep.returncode
        if dep.returncode:
            status['status'] = 'preflight_failed'
        elif script:
            with (output / 'execution.log').open('wb') as log:
                argv = ['sh', '-c', 'export PATH=/bootstrap/fixture-tools:$PATH; exec bash "$1"',
                        'h-fixture', f'/workspace/{script}']
                env = ['env', 'H_VALIDATION_SKILLS=/workspace/.claude/skills',
                       'H_VALIDATION_EXECUTIONS=/bootstrap/executions.jsonl']
                if 'hooks' in sources:
                    env.append('H_VALIDATION_HOOKS=/workspace/.claude/hooks')
                execution = clocked_fixture(start, [*env, *argv], config['time_budget_seconds'], log)
            status.update(execution_exit_code=execution.returncode,
                          status='passed' if execution.returncode == 0 else 'execution_failed')
        else:
            status['status'] = 'passed'
    except (OSError, subprocess.SubprocessError) as exc:
        status['error'] = str(exc)
    finally:
        remove(cli, name)
    exercised = successful_scripts(evidence) if script and status['status'] == 'passed' else set()
    return dict(status, seconds=round(time.monotonic() - started, 3),
                executed_scripts=sorted(set(programs) & exercised),
                untested_scripts=sorted(set(programs) - exercised))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path, help='Resolved Proposer configuration JSON')
    parser.add_argument('--h', required=True, type=Path, help='Host-independent H library')
    parser.add_argument('--output', required=True, type=Path, help='New output directory')
    parser.add_argument('--fixture', type=Path, help='Fixture directory copied into the validation workspace')
    parser.add_argument('--script', help='Optional shell file within the fixture, run after preflight')
    parser.add_argument('--image-archive', type=Path, help='Load the Actor image from this archive if absent')
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    cli = container_cli()
    ensure_image(cli, config['image'], args.image_archive)
    output = args.output.resolve()
    if output.is_relative_to(args.h.resolve()):
        parser.error('--output must be outside H')
    output.mkdir(parents=True, exist_ok=False)
    try:
        result = validate(cli, config, args.h.resolve(), output,
                          args.fixture.resolve() if args.fixture else None, args.script)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result = {'status': 'error', 'error': str(exc)}
    (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print(output / 'result.json')
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
