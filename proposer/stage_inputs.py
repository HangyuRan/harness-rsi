"""Stage recorded Actor tasks, their original inputs and their complete attempts."""
import argparse
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
CAPTURE_FILES = ('review-summary.json', 'capture.json', 'server.log', 'browser.log',
                 'desktop.png', 'tablet.png', 'mobile.png')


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


def reuse_file(source, target):
    """Formal round outputs are archived; share their bytes with the read-only inputs."""
    try:
        os.link(source, target)
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.EMLINK):
            raise
        shutil.copy2(source, target)


def review_files(review, key):
    """Find a task's available offline evidence, including unsuccessful captures."""
    if Path(key).name != key or key in ('', '.', '..'):
        raise ValueError(f'Invalid review task identifier: {key}')
    root = review.parent.resolve() / review.name
    if not root.exists() and not root.is_symlink():
        return {}
    paths = [(Path('review-captures') / key / name, Path('verification') / name)
             for name in CAPTURE_FILES]
    paths.append((Path('review-evidence') / key / 'activity.json', Path('activity.json')))
    found = {}
    for relative, destination in paths:
        path = root / relative
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise ValueError(f'File points outside the review directory: {path}')
        if resolved.is_file():
            found[destination] = resolved
        elif path.exists() or path.is_symlink():
            raise ValueError(f'Expected a regular review file: {path}')
    return found


def stage_review(data, row, files):
    task = Path('experience') / row['id']
    if (data / task).is_symlink():
        raise ValueError(f'Expected a task directory in the experience archive: {task}')
    for relative, source in files.items():
        dest = task / relative
        (data / dest.parent).mkdir(exist_ok=True)
        reuse_file(source, data / dest)
        if relative.parent == Path('verification'):
            row['verification'] = str(dest.parent)
        else:
            row['activity'] = str(dest)


def archive_tree(source, target, *, exclude=(), materials_root=None, sandbox_mounts=()):
    """Mirror regular files, sharing storage. Keep only links resolving inside this archive.

    Links to absent or container-only objects and runtime sockets have no portable file
    contents. Their original paths and targets remain in the original run and in the
    returned metadata. Never traverse a link into the preparer's home or root filesystem.
    """
    skipped = []
    source = source.resolve()
    if materials_root is not None and not source.is_relative_to(materials_root):
        raise ValueError(f'Supplied material points outside the prepared dataset: {source}')
    def walk(src, dst, parents=()):
        dst.mkdir(exist_ok=True)
        with os.scandir(src) as stream:
            entries = list(stream)
        for entry in entries:
            path = Path(entry.path)
            out = dst / entry.name
            rel = out.relative_to(target).as_posix()
            if rel in exclude:
                continue
            if entry.is_symlink():
                link = os.readlink(path)
                if materials_root is not None:
                    # Prepared dataset links carry actual supplied files. Dereference
                    # them inside the trusted dataset, or fail instead of dropping one.
                    resolved = path.resolve(strict=True)
                    if not resolved.is_relative_to(materials_root):
                        raise ValueError(f'Supplied material points outside the prepared dataset: {path}')
                    if resolved.is_dir():
                        if resolved in (*parents, src):
                            raise ValueError(f'Recursive supplied material directory: {path}')
                        walk(resolved, out, (*parents, src))
                    elif resolved.is_file():
                        reuse_file(resolved, out)
                    else:
                        raise ValueError(f'Unsupported supplied material: {path}')
                    continue
                candidate = Path(os.path.abspath(path.parent / link))
                for prefix, archive, destination in ((source, source, target), *sandbox_mounts):
                    if candidate.is_relative_to(prefix):
                        archived = archive / candidate.relative_to(prefix)
                        try:
                            resolved = archived.resolve(strict=True)
                        except (OSError, RuntimeError):
                            break
                        if resolved.is_relative_to(archive):
                            out.symlink_to(os.path.relpath(destination / resolved.relative_to(archive), out.parent))
                            break
                if not out.is_symlink():
                    skipped.append({'path': rel, 'link_target': link})
            elif entry.is_dir(follow_symlinks=False):
                walk(path, out, (*parents, src))
            elif entry.is_file(follow_symlinks=False):
                reuse_file(path, out)
            elif materials_root is not None:
                raise ValueError(f'Unsupported supplied material: {path}')
            else:
                skipped.append({'path': rel, 'file_type': 'runtime special file'})
    walk(source, target)
    return skipped


def stage(report, source, output, datasets=None, *, review=None, experience_only=False, expected_ids=None):
    rows = json.loads(report.read_text())
    order = [row['id'] for row in rows]
    ids = set(order)
    if not order or len(ids) != len(order) or any(not k or Path(k).name != k or k in ('.', '..') for k in ids):
        raise ValueError('Expected a nonempty report containing distinct task identifiers')
    if expected_ids is not None and order != list(expected_ids):
        raise ValueError(f'Task order in {report} differs from the configured round')
    instructions = instructions_from(source, ids)
    if review is None:
        review = report.parent.parent / 'review'
    if datasets is None and source.is_dir() and (source.parent / 'webpage').is_dir():
        datasets = source.parent
    if output.exists():
        raise FileExistsError(f'Select a fresh staging directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='stage-', dir=output.parent) as scratch:
        data = Path(scratch) / 'inputs'
        data.mkdir()
        index = []
        special = []
        def capture_tree(src, dst, *, exclude=(), materials=False, mounts=()):
            if experience_only:
                entries = archive_tree(src, dst, exclude=exclude, sandbox_mounts=mounts,
                                       materials_root=datasets.resolve() if materials else None)
                for item in entries:
                    item['path'] = str(dst.relative_to(data) / item['path'])
                special.extend(entries)
            else:
                dst.mkdir(exist_ok=True)
                flags = [f'--exclude=/{path}' for path in exclude]
                subprocess.run(['rsync', '-aL' if materials else '-a', *flags, '--',
                                str(src) + '/', str(dst) + '/'], check=True)

        for row in rows:
            key = row['id']
            relative = Path('experience') / key
            target = data / relative
            task = target / 'task'
            task.mkdir(parents=True)
            (task / 'original-instruction.md').write_bytes(instructions[key])
            attempts = []
            site = target / 'workspace'
            original_site = report.parent / row['workspace']
            if experience_only and not original_site.resolve().is_relative_to(report.parent.resolve()):
                raise ValueError(f'Workspace is outside its formal round results: {original_site}')
            mounts = ((Path('/workspace'), original_site, site),)
            for attempt in row['attempts']:
                original = report.parent / attempt['directory']
                local = target / 'attempts' / str(int(attempt['number']))
                local.mkdir(parents=True)
                if experience_only and not original.resolve().is_relative_to(report.parent.resolve()):
                    raise ValueError(f'Attempt is outside its formal round results: {original}')
                mounts = ((Path('/workspace'), original_site, site), (Path('/tmp'), original / 'tmp', local / 'tmp'))
                capture_tree(original, local, mounts=mounts)
                prompts = sorted((local / 'tmp').glob('v2w_prompt_*.txt'))
                if prompts:
                    prompt = task / 'actor-prompt.txt'
                    if experience_only:
                        prompt.unlink(missing_ok=True)
                        reuse_file(prompts[0], prompt)
                    else:
                        shutil.copyfile(prompts[0], prompt)
                recorded = set(os.listdir(local))
                def saved(name):
                    return str((local / name).relative_to(data)) if name in recorded else None

                attempts.append({
                    'directory': str(local.relative_to(data)),
                    'actor_stream': saved('actor-stream.jsonl'),
                    'native_trajectory': sorted(str(f.relative_to(data)) for f in (local / 'trace').rglob('*.jsonl')),
                    'receipt': saved('receipt.json'),
                    'temporary_artifacts': saved('tmp'),
                    'file_history': saved('file-history'),
                })
            site.mkdir()
            capture_tree(original_site, site, exclude=('CLAUDE.md', '.claude/skills', '.claude/hooks'), mounts=mounts)
            materials = site
            if datasets is not None:
                materials = task
                for folder in ('prototypes', 'resources'):
                    capture_tree(datasets / 'webpage' / key / folder, task / folder, materials=True)
            entry = {'id': key, 'task': str(task.relative_to(data)), 'attempts': attempts,
                     'reference_images': str((materials / 'prototypes').relative_to(data)),
                     'provided_resources': str((materials / 'resources').relative_to(data)),
                     'generated_workspace': str(site.relative_to(data))}
            stage_review(data, entry, review_files(review, key))
            index.append(entry)
        if experience_only:
            reuse_file(report, data / 'run-record.json')
            if special:
                (data / 'runtime-links.json').write_text(json.dumps(special, indent=2) + '\n')
        else:
            shutil.copyfile(report, data / 'round1-run-record.json')
            for schema in ('contract.schema.json', 'hooks.schema.json'):
                shutil.copyfile(HERE.parent / 'harness' / schema, data / schema)
            shutil.copyfile(HERE / 'inputs.md', data / 'README.md')
        (data / 'index.json').write_text(json.dumps(index, indent=2) + '\n')
        data.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True, help='Actor run report in recorded task order')
    parser.add_argument('--instructions', type=Path, required=True,
                        help='Prepared task-inputs directory, original actor-inputs directory, or dataset tar')
    parser.add_argument('--datasets', type=Path, help='Prepared root containing webpage/<id>/; inferred beside task-inputs')
    parser.add_argument('--review', type=Path, help='Offline review export (defaults to the round review directory)')
    parser.add_argument('--output', type=Path, required=True, help='New staged input directory')
    args = parser.parse_args()
    stage(args.report.resolve(), args.instructions.resolve(), args.output.resolve(), args.datasets, review=args.review)
    print(args.output.resolve())
