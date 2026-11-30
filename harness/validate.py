"""Validate an H in a fresh CPU Actor container with the rollout's dependency preflight."""
import argparse
import json
import os
from pathlib import Path
import runpy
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
              *mount(snapshot / 'orchestrator.md', '/workspace/CLAUDE.md'),
              *mount(snapshot / 'capabilities', '/workspace/.claude/skills'),
              *mount(PREFLIGHT, '/bootstrap/h_dependencies.py')]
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
                execution = subprocess.run([*start, 'bash', f'/workspace/{script}'], stdout=log,
                                           stderr=subprocess.STDOUT, timeout=config['time_budget_seconds'])
            status.update(execution_exit_code=execution.returncode,
                          status='passed' if execution.returncode == 0 else 'execution_failed')
        else:
            status['status'] = 'passed'
    except (OSError, subprocess.SubprocessError) as exc:
        status['error'] = str(exc)
    finally:
        remove(cli, name)
    return dict(status, seconds=round(time.monotonic() - started, 3))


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
