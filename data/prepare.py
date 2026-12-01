"""Stage frozen WebUniverse inputs or official Vision2Web L1 projects."""
import argparse
import fcntl
import filecmp
import json
import re
import runpy
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE.parent / 'configs/experiment.json'
ORDER = HERE / 'evolution-order.txt'
WORKFLOW = HERE / 'l1-workflow.json'
VIEWS = ('desktop', 'tablet', 'mobile')
PREFIX = 'data/webuniverse-evolution128-v2-20261126'


def load_protocol(config):
    """Return the original frozen protocol, the effective protocol, and its optional batch amendment."""
    original = json.loads(config.read_text())
    reference = original.pop('batch_amendment', None)
    if reference is None:
        return original, original, None
    amendment = json.loads((config.parent / reference).read_text())
    first = amendment['effective_from_round']
    sizes = original['webuniverse']['batch_sizes']
    remaining = amendment['remaining_batch_sizes']
    if (type(first) is not int or not 3 <= first <= len(sizes)
            or not isinstance(remaining, list) or any(type(s) is not int or s <= 0 for s in remaining)
            or sum(remaining) != sum(sizes[first - 1:])):
        raise ValueError('A batch amendment must cover every remaining task after the first two rounds')
    web = original['webuniverse'] | {'batch_sizes': sizes[:first - 1] + remaining}
    return original, original | {'webuniverse': web}, amendment


def batch_ids(order, sizes, number):
    if not 1 <= number <= len(sizes):
        raise ValueError(f'Batch number must be between 1 and {len(sizes)}')
    start = sum(sizes[:number - 1])
    return order[start:start + sizes[number - 1]]


def selected(order, batch=None):
    ids = order.read_text().splitlines()
    if (len(ids) != 128 or len(set(ids)) != len(ids)
            or any(not re.fullmatch(r'webuniverse-[0-9]{5}', name) for name in ids)):
        raise ValueError(f'{order} must contain the 128 distinct WebUniverse IDs')
    if batch is None:
        return ids
    _, protocol, _ = load_protocol(DEFAULT_CONFIG)
    return batch_ids(ids, protocol['webuniverse']['batch_sizes'], batch)


def target(root, task, rel):
    site = root / 'webpage' / task
    parts = rel.parts
    if rel == PurePosixPath('instruction.md'):
        return root / 'task-inputs' / task / 'original-instruction.md'
    if parts[0] == 'assets' and len(parts) >= 2 and '..' not in parts:
        return site / 'resources' / Path(*parts[1:])
    if len(parts) == 2 and parts[0] == 'reference':
        for view in VIEWS:
            if parts[1] == f'page__{view}.jpg':
                return site / 'prototypes' / f'{view}.jpg'
    raise ValueError(f'Unexpected WebUniverse input {task}/{rel}')


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')


def stage_frozen(source, stage, ids, prefix, workflow, order):
    wanted = set(ids)
    if source.is_dir():
        manifest = json.loads((source / 'manifest.json').read_text())
        source_ids = (source / 'ids.txt').read_text().splitlines()
        for name in ids:
            directory = source / 'actor-inputs' / name
            for path in directory.rglob('*'):
                if path.is_symlink():
                    raise ValueError(f'Unexpected link at {path}')
                if path.is_file():
                    dest = target(stage, name, path.relative_to(directory))
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, dest)
    else:
        archive_root = PurePosixPath(prefix)
        manifest, source_ids = None, None
        with tarfile.open(source, 'r:*') as archive:
            for entry in archive:
                path = PurePosixPath(entry.name)
                if not path.is_relative_to(archive_root):
                    continue
                rel = path.relative_to(archive_root)
                if entry.isdir():
                    continue
                if rel in (PurePosixPath('manifest.json'), PurePosixPath('ids.txt')):
                    if not entry.isfile():
                        raise ValueError(f'Invalid archive member {path}')
                    with archive.extractfile(entry) as stream:
                        if rel.name == 'manifest.json':
                            manifest = json.load(stream)
                        else:
                            source_ids = stream.read().decode().splitlines()
                if len(rel.parts) < 3 or rel.parts[0] != 'actor-inputs' or rel.parts[1] not in wanted:
                    continue
                if not entry.isfile() or '..' in rel.parts:
                    raise ValueError(f'Invalid archive member {path}')
                dest = target(stage, rel.parts[1], PurePosixPath(*rel.parts[2:]))
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(entry) as stream, dest.open('xb') as out:
                    shutil.copyfileobj(stream, out)
    if source_ids != selected(order) or not isinstance(manifest, list):
        raise ValueError('Frozen ids.txt or manifest.json is missing or differs from the supplied order')
    rows = {row['id']: row for row in manifest}
    for name in ids:
        row = rows[name]
        files = row['actor_file_manifest']
        expected = set()
        for item in files:
            dest = target(stage, name, PurePosixPath(item['path']))
            if not dest.is_file() or dest.stat().st_size != item['bytes']:
                raise ValueError(f'{name}/{item["path"]} differs from frozen manifest')
            expected.add(dest)
        site = stage / 'webpage' / name
        meta = stage / 'task-inputs' / name
        actual = {p for folder in (site, meta) for p in folder.rglob('*') if p.is_file()}
        if actual != expected or not (meta / 'original-instruction.md').is_file():
            raise ValueError(f'{name} has unexpected or missing Actor inputs')
        (site / 'resources').mkdir(exist_ok=True)
        shutil.copyfile(workflow, site / 'workflow.json')
        save_json(meta / 'source.json', {k: row[k] for k in ('id', 'source_url', 'source_host', 'variant')})


def stage_official(source, stage, tasks):
    # The upstream module contains just the three prompts and their selector.
    prompts = runpy.run_path(str(HERE.parent / 'actor/vision2web/inference/prompts.py'))
    prompt = prompts['get_prompt_for_task']('webpage')
    if (source / 'webpage').is_dir():
        source = source / 'webpage'
    dirs = sorted(path.name for path in source.iterdir() if path.is_dir() and not path.name.startswith('.'))
    ids = tasks or dirs
    if not ids or len(set(ids)) != len(ids) or set(ids) - set(dirs):
        raise ValueError('Supply distinct IDs present in the official webpage dataset')
    for name in ids:
        project = source / name
        site = stage / 'webpage' / name
        for group in ('prototypes', 'resources'):
            shutil.copytree(project / group, site / group)
        shutil.copyfile(project / 'workflow.json', site / 'workflow.json')
        meta = stage / 'task-inputs' / name
        save_json(meta / 'source.json', {'id': name, 'dataset': 'Vision2Web L1', 'variant': 'webpage'})
        (meta / 'original-instruction.md').write_text(prompt)
    return ids


def validate_site(project):
    steps = json.loads((project / 'workflow.json').read_text())
    if (not isinstance(steps, list) or not steps
            or any(not step.get('prototype') or step.get('content') for step in steps)):
        raise ValueError(f'{project.name}: expected a screenshot-only L1 workflow')
    for view in VIEWS:
        if not (project / 'prototypes' / (view + '.jpg')).is_file():
            raise ValueError(f'{project.name}: missing {view} prototype')


def same_files(left, right):
    a = {p.relative_to(left) for p in left.rglob('*') if p.is_file()}
    b = {p.relative_to(right) for p in right.rglob('*') if p.is_file()}
    return a == b and all(filecmp.cmp(left / name, right / name, shallow=False) for name in a)


def prepare(args):
    output = args.output.expanduser().resolve()
    source = args.source.expanduser().resolve(strict=True)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.staging-', dir=output) as tmp:
        stage = Path(tmp)
        if args.dataset == 'webuniverse':
            ids = selected(args.order, args.batch)
            if args.tasks_file:
                requested = args.tasks_file.read_text().splitlines()
                if not requested or [name for name in ids if name in set(requested)] != requested:
                    raise ValueError('Task list must be a nonempty subsequence of the frozen order')
                ids = requested
            stage_frozen(source, stage, ids, args.prefix, args.workflow, args.order)
        else:
            ids = stage_official(source, stage, args.task)
        for name in ids:
            validate_site(stage / 'webpage' / name)
        with (output / '.prepare.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            pending = []
            for group in ('webpage', 'task-inputs'):
                (output / group).mkdir(exist_ok=True)
                for name in ids:
                    staged, dest = stage / group / name, output / group / name
                    if dest.exists():
                        if not same_files(staged, dest):
                            raise ValueError(f'Existing inputs differ at {dest}. Use a fresh output directory.')
                    else:
                        pending.append((staged, dest))
            for staged, dest in pending:
                staged.rename(dest)
            names = stage / 'selected.txt'
            names.write_text('\n'.join(ids) + '\n')
            names.replace(output / 'selected.txt')
    return ids


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='dataset', required=True)
    for kind in ('list', 'webuniverse', 'vision2web'):
        sub = commands.add_parser(kind)
        if kind != 'vision2web':
            sub.add_argument('--order', type=Path, default=ORDER)
            selector = sub.add_mutually_exclusive_group()
            selector.add_argument('--batch', type=int)
            if kind == 'webuniverse':
                selector.add_argument('--tasks-file', type=Path)
        if kind != 'list':
            sub.add_argument('--source', required=True, type=Path)
            sub.add_argument('--output', required=True, type=Path)
        if kind == 'webuniverse':
            sub.add_argument('--workflow', type=Path, default=WORKFLOW)
            sub.add_argument('--prefix', default=PREFIX, help='Dataset directory inside tar archive')
        elif kind == 'vision2web':
            sub.add_argument('--task', action='append')
    args = p.parse_args()
    if args.dataset == 'list':
        print('\n'.join(selected(args.order, args.batch)))
    else:
        print(f'Prepared {len(prepare(args))} projects at {args.output}')


if __name__ == '__main__':
    main()
