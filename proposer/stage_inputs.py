"""Stage eight recorded Actor tasks, their original inputs and their complete attempts."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent


def instructions_from(source, ids):
    if source.is_dir():
        found = {}
        for key in ids:
            path = source / key / 'original-instruction.md'
            if not path.is_file():
                path = source / key / 'instruction.md'
            found[key] = path.read_bytes()
        return found
    found = {}
    with tarfile.open(source, 'r:*') as archive:
        for item in archive:
            parts = Path(item.name).parts
            if item.isfile() and len(parts) >= 3 and parts[-3] == 'actor-inputs' and parts[-1] == 'instruction.md':
                key = parts[-2]
                if key in ids:
                    found[key] = archive.extractfile(item).read()
                    if set(found) == ids:
                        break
    if set(found) != ids:
        raise FileNotFoundError(f'Missing original instructions for: {sorted(ids - set(found))}')
    return found


def stage(report, source, output, datasets=None):
    rows = json.loads(report.read_text())
    ids = {row['id'] for row in rows}
    if len(rows) != 8 or len(ids) != 8 or any(Path(key).name != key or key in ('.', '..') for key in ids):
        raise ValueError('Bootstrap requires a report containing eight distinct task identifiers')
    instructions = instructions_from(source, ids)
    if datasets is None and source.is_dir() and (source.parent / 'webpage').is_dir():
        datasets = source.parent
    if output.exists():
        raise FileExistsError(f'Select a fresh staging directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='stage-', dir=output.parent) as scratch:
        data = Path(scratch) / 'inputs'
        data.mkdir()
        index = []
        for row in rows:
            key = row['id']
            relative = Path('experience') / key
            target = data / relative
            task = target / 'task'
            task.mkdir(parents=True)
            (task / 'original-instruction.md').write_bytes(instructions[key])
            attempts = []
            for attempt in row['attempts']:
                original = report.parent / attempt['directory']
                local = target / 'attempts' / str(int(attempt['number']))
                local.mkdir(parents=True)
                subprocess.run(['rsync', '-a', '--', str(original) + '/', str(local) + '/'], check=True)
                prompts = sorted((local / 'tmp').glob('v2w_prompt_*.txt'))
                if prompts:
                    shutil.copyfile(prompts[0], task / 'actor-prompt.txt')
                def saved(name):
                    path = local / name
                    return str(path.relative_to(data)) if path.exists() else None

                attempts.append({
                    'directory': str(local.relative_to(data)),
                    'actor_stream': saved('actor-stream.jsonl'),
                    'native_trajectory': sorted(str(f.relative_to(data)) for f in (local / 'trace').rglob('*.jsonl')),
                    'receipt': saved('receipt.json'),
                    'temporary_artifacts': saved('tmp'),
                    'file_history': saved('file-history'),
                })
            site = target / 'workspace'
            site.mkdir()
            original_site = report.parent / row['workspace']
            subprocess.run(['rsync', '-a', '--exclude=/CLAUDE.md', '--exclude=/.claude/skills', '--',
                            str(original_site) + '/', str(site) + '/'], check=True)
            materials = site
            if datasets is not None:
                materials = task
                for folder in ('prototypes', 'resources'):
                    subprocess.run(['rsync', '-aL', '--', str(datasets / 'webpage' / key / folder),
                                    str(task) + '/'], check=True)
            index.append({'id': key, 'task': str(task.relative_to(data)), 'attempts': attempts,
                          'reference_images': str((materials / 'prototypes').relative_to(data)),
                          'provided_resources': str((materials / 'resources').relative_to(data)),
                          'generated_workspace': str(site.relative_to(data))})
        shutil.copyfile(report, data / 'round1-run-record.json')
        shutil.copyfile(HERE.parent / 'harness/contract.schema.json', data / 'contract.schema.json')
        shutil.copyfile(HERE / 'inputs.md', data / 'README.md')
        (data / 'index.json').write_text(json.dumps(index, indent=2) + '\n')
        data.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True, help='Actor run report in recorded task order')
    parser.add_argument('--instructions', type=Path, required=True,
                        help='Prepared task-inputs directory, original actor-inputs directory, or dataset tar')
    parser.add_argument('--datasets', type=Path, help='Prepared root containing webpage/<id>/; inferred beside task-inputs')
    parser.add_argument('--output', type=Path, required=True, help='New staged input directory')
    args = parser.parse_args()
    stage(args.report.resolve(), args.instructions.resolve(), args.output.resolve(), args.datasets)
    print(args.output.resolve())
