"""Prepare one real CPU task container, using the Actor's workspace and H preflight."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from common import load_settings
from inference import container_env, inspect_image
from worker import Config, DatasetManager, DurableSandbox, InferenceEngine


async def prepare(project_name, output):
    settings = load_settings()
    cfg = Config()
    cfg.datasets_dir = settings['datasets']
    cfg.results_dir = output
    cfg.inference.framework = 'claude_code'
    cfg.inference.model = settings['config']['model']
    cfg.sandbox.image = settings['image']
    engine = InferenceEngine(cfg)
    project = DatasetManager(cfg.datasets_dir).get_project(project_name, 'webpage')
    if project is None:
        raise ValueError(f'Unknown webpage task: {project_name}')
    workspace = engine._get_project_workspace(project)
    workspace.mkdir(parents=True, exist_ok=False)
    engine._copy_project_files(project, workspace)
    logs = output / '_preflight' / project_name
    for child in ['trace', 'file-history', 'tmp']:
        (logs / child).mkdir(parents=True)
    env = container_env(settings)
    inspect_image(settings, env)
    os.environ.update(env, V2W_BIND_WORKSPACE=str(workspace), V2W_BIND_TRACE=str(logs / 'trace'),
                      V2W_STREAM_LOG_DIR=str(logs), V2W_CONTAINER_SUFFIX=f'preflight-{os.getpid()}')
    sandbox = DurableSandbox(image_name=settings['image'], logger=engine.logger)
    try:
        if not await sandbox.create_container(workspace, container_name=engine._generate_container_name(project)):
            raise RuntimeError('Could not create the task container')
        await sandbox.start_container(workspace)
        code, stdout, stderr = await sandbox.exec_command(
            workspace, "python -c 'import sys, PIL, numpy; print(sys.executable, PIL.__version__, numpy.__version__)'")
        if code:
            raise RuntimeError(stderr or stdout)
        receipt = {'task': project_name, 'status': 'ready', 'workspace': str(workspace),
                   'h': os.getenv('V2W_H0_DIR') or None, 'python_pillow_numpy': stdout.strip(),
                   'dependency_seconds': sandbox.dependency_seconds, 'log': str(logs / 'dependency-preflight.log')}
        (logs / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        print(json.dumps(receipt, indent=2))
    finally:
        if sandbox.get_container_id(workspace):
            await sandbox.stop_container(workspace)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    asyncio.run(prepare(args.project, args.output.resolve()))
