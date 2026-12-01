"""Prepare one read-only Evolution input tree from a single formal experiment."""
import json
import shutil
import tempfile
from pathlib import Path

from proposer.runner import same_library
from proposer.stage_inputs import archive_tree, reuse_file, stage


def load(path):
    return json.loads(path.read_text())


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')


def round_harness(number):
    return None if number == 1 else f'H{number - 2}'


def completed_output(root, number):
    bootstrap = number == 1
    base = root / 'bootstrap' if bootstrap else root / 'evolution' / f'round-{number:02}'
    run = base / 'run'
    if load(run / 'run-result.json').get('status') != 'completed':
        raise ValueError(f'Expected completed Proposer output for round {number} at {run}')
    work = run / 'workspace'
    report = work / ('bootstrap_report.md' if bootstrap else 'evolution_report.md')
    h = work / ('H0' if bootstrap else 'H')
    for path in (report, h / 'orchestrator.md'):
        if not path.is_file():
            raise FileNotFoundError(path)
    return h, report


def experience_source(root, number, latest, expected):
    directory = root / f'round-{number:02}'
    report = directory / 'results/report.json'
    rows = load(report)
    if ((directory / 'tasks.txt').read_text().splitlines() != expected
            or [row['id'] for row in rows] != expected or not expected
            or any(row['status'] not in {'success', 'failed', 'timeout'} for row in rows)):
        raise ValueError(f'Round {number} needs a terminal report matching the configured task list')
    # Historical E1 already exists in the Bootstrap input archive. Each later
    # evolution archives its own new experience before it becomes history.
    archived = None
    if number < latest:
        if number == 1:
            archived = root / 'bootstrap/inputs'
        else:
            archived = root / 'evolution' / f'round-{number:02}' / 'inputs/new_experience'
        if not (archived / 'index.json').is_file():
            archived = None
    if archived:
        if [r['id'] for r in load(archived / 'index.json')] != expected:
            raise ValueError(f'Archive {archived} does not match round {number}')
        record = archived / ('round1-run-record.json' if number == 1 else 'run-record.json')
        if load(record) != rows:
            raise ValueError(f'Archived run record at {record} differs from {report}')
    recorded_h = load(directory / 'h-source.json')
    if (recorded_h is None) != (number == 1):
        raise ValueError(f'Unexpected recorded harness for formal round {number}: {recorded_h}')
    return {'round': number, 'harness': round_harness(number), 'actor_h_source': recorded_h,
            'tasks': expected,
            'round_directory': str(directory), 'report': str(report),
            'instructions': str(directory / 'datasets/task-inputs'),
            'datasets': str(directory / 'datasets'),
            'experience_archive': str(archived) if archived else None}


def stage_round(info, target):
    if not info['experience_archive']:
        stage(Path(info['report']), Path(info['instructions']), target,
              Path(info['datasets']), expected_ids=info['tasks'], experience_only=True)
        return
    source = Path(info['experience_archive'])
    target.mkdir()
    extra = archive_tree(source / 'experience', target / 'experience')
    reuse_file(source / 'index.json', target / 'index.json')
    record_name = 'round1-run-record.json' if info['round'] == 1 else 'run-record.json'
    reuse_file(source / record_name, target / 'run-record.json')
    preserved = source / 'runtime-links.json'
    unavailable = load(preserved) if preserved.is_file() else []
    for item in extra:
        parts = Path(item['path']).parts
        if len(parts) >= 3 and parts[1] == 'task' and parts[2] in ('prototypes', 'resources'):
            raise ValueError(f'Unavailable archived task material: {source}/experience/{item["path"]}')
        item['path'] = 'experience/' + item['path']
    if unavailable or extra:
        dump(target / 'runtime-links.json', unavailable + extra)


def prepare(experiment_root, round_number, inputs, batches):
    """Publish immutable, reusable inputs and return their host provenance."""
    root = Path(experiment_root).resolve()
    inputs = Path(inputs).resolve()
    if round_number < 2 or round_number not in batches:
        raise ValueError('Evolution needs a configured experience round numbered 2 or later')
    collection = [experience_source(root, n, round_number, list(batches[n]))
                  for n in range(1, round_number + 1)]
    reports = []
    current = None
    for n in range(1, round_number):
        produced, report = completed_output(root, n)
        used = root / f'round-{n + 1:02}' / 'h-used'
        if not same_library(used, produced):
            raise ValueError(f'Actor harness {used} differs from the completed H{n - 1} at {produced}')
        reports.append({'round': n, 'operation': 'bootstrap' if n == 1 else 'evolution',
                        'input_harness': round_harness(n), 'output_harness': f'H{n - 1}',
                        'path': f'reports/round-{n:02}-{report.name}', 'source': str(report)})
        current = used
    schema = Path(__file__).resolve().parents[1] / 'harness/contract.schema.json'
    sources = {'round': round_number, 'current_harness_version': round_harness(round_number),
               'output_harness_version': f'H{round_number - 1}', 'current_h': str(current),
               'schema': str(schema), 'new_experience': collection[-1],
               'historical_experience': collection[:-1], 'reports': reports}
    provenance = inputs.parent / 'sources.json'
    if provenance.exists() and load(provenance) != sources:
        raise ValueError(f'Existing Evolution inputs have different sources: {inputs}')
    if inputs.exists():
        if not provenance.is_file():
            raise FileNotFoundError(provenance)
        return sources
    inputs.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=inputs.parent, prefix='.stage-') as scratch:
        tree = Path(scratch) / 'inputs'
        memory = tree / 'memory'
        (memory / 'reports').mkdir(parents=True)
        shutil.copyfile(schema, tree / 'contract.schema.json')
        shutil.copytree(current, tree / 'current_h', symlinks=True)
        for link in (tree / 'current_h').rglob('*'):
            if link.is_symlink() and not link.resolve(strict=True).is_relative_to(tree / 'current_h'):
                raise ValueError(f'Harness symlink must resolve inside current_h: {link}')
        stage_round(collection[-1], tree / 'new_experience')
        rounds = []
        for info, report in zip(collection[:-1], reports):
            name = f"round-{info['round']:02}"
            stage_round(info, memory / name)
            shutil.copyfile(report['source'], memory / report['path'])
            rounds.append({'round': info['round'], 'harness': info['harness'], 'directory': name,
                           'index': f'{name}/index.json', 'run_record': f'{name}/run-record.json',
                           'report': report['path']})
        dump(memory / 'index.json', {'rounds': rounds,
                                     'reports': [{k: v for k, v in r.items() if k != 'source'} for r in reports]})
        marker = Path(scratch) / 'sources.json'
        dump(marker, sources)
        marker.replace(provenance)
        tree.rename(inputs)
    return sources
