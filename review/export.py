"""Export Actor artifacts and build a standalone review HTML for each task."""
import argparse
import base64
from collections import Counter
import fcntl
import html
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
import zipfile

from .activity import analyze_attempt, capabilities
from .report import collect, write_json
from .watch_network import podman_command

HERE = Path(__file__).resolve().parent
CHUNK = 393216
PAYLOAD = '<script type="application/octet-stream"'
FOOTER = b'<script>packReady()</script>\n</body>\n</html>\n'
STORED = {'.png', '.jpg', '.jpeg', '.webp', '.gz', '.woff2', '.zip'}


def paths(root, prefix):
    """Keep regular files, empty directories, and links, without following links."""
    for directory, subdirs, files in os.walk(root):
        base = Path(directory)
        if not subdirs and not files:
            yield base, (Path(prefix) / base.relative_to(root)).as_posix() + '/'
        for name in list(subdirs):
            if (base / name).is_symlink():
                files.append(name)
                subdirs.remove(name)
        for name in files:
            path = base / name
            if path.is_symlink() or path.is_file():
                yield path, (Path(prefix) / path.relative_to(root)).as_posix()


def zip_entry(archive, path, dest):
    if path.is_symlink():
        info = zipfile.ZipInfo(dest)
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, os.fsencode(os.readlink(path)))
    else:
        mode = zipfile.ZIP_STORED if path.suffix.lower() in STORED else zipfile.ZIP_DEFLATED
        archive.write(path, dest, compress_type=mode)


def write_html(binary, output, desc):
    """Index deflated entries and embed the ZIP in seekable base64 chunks."""
    binary.seek(0)
    with zipfile.ZipFile(binary, 'r') as archive:
        desc['files'] = []
        for item in archive.infolist():
            binary.seek(item.header_offset + 26)
            extra = sum(struct.unpack('<HH', binary.read(4)))
            desc['files'].append([item.filename, item.header_offset + 30 + extra, item.compress_size,
                                  item.file_size, item.compress_type, int(stat.S_ISLNK(item.external_attr >> 16))])
    binary.seek(0, 2)
    packed = binary.tell()
    desc.update(packed=packed, chunks=[])
    parts = []
    length = 0
    for number, offset in enumerate(range(0, packed, CHUNK)):
        start = f'{PAYLOAD} id="{html.escape(desc["id"], quote=True)}-{number}">'.encode()
        raw = min(CHUNK, packed - offset)
        encoded = 4 * ((raw + 2) // 3)
        desc['chunks'].append([length + len(start), encoded, raw])
        parts.append((start, raw))
        length += len(start) + encoded + len(b'</script>\n')
    header = (HERE / 'viewer.html').read_text().replace('{task}', html.escape(desc['id'])).encode()
    js = b'</script>\n<script>\n' + (HERE / 'viewer.js').read_bytes() + b'</script>\n'
    idx = {'chunk': CHUNK, 'tasks': [desc], 'offset': '000000000000', 'total': '000000000000'}

    def index_bytes():
        return json.dumps(idx, ensure_ascii=True, separators=(',', ':')).replace('<', r'\u003c').encode()

    first_byte = len(header) + len(index_bytes()) + len(js)
    idx.update(offset=f'{first_byte:012}', total=f'{first_byte + length + len(FOOTER):012}')
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as file:
        pending = Path(file.name)
        try:
            file.write(header + index_bytes() + js)
            binary.seek(0)
            for start, raw in parts:
                file.write(start + base64.b64encode(binary.read(raw)) + b'</script>\n')
            file.write(FOOTER)
            if file.tell() != int(idx['total']):
                raise ValueError('HTML payload length differs from index')
            file.flush()
            pending.replace(output)
        finally:
            pending.unlink(missing_ok=True)


def pack(task, inputs, output, capture_dir, evidence_dir):
    name = task['id']
    site, meta = inputs / 'webpage' / name, inputs / 'task-inputs' / name
    for item in [meta / 'source.json', meta / 'original-instruction.md', site / 'workflow.json',
                 *(site / 'prototypes' / (view + '.jpg') for view in ('desktop', 'tablet', 'mobile'))]:
        if not item.is_file():
            raise FileNotFoundError(item)
    source_record = json.loads((meta / 'source.json').read_text())
    files = dict((dest, path) for folder, prefix in [
        (Path(task['workspace']), 'workspace'), (site, 'input'), (meta, 'input'),
        (capture_dir, 'review/deployed')] for path, dest in paths(folder, prefix))
    for file in ('statistics.json', 'task-report.json'):
        files['review/' + file] = evidence_dir / file
    traces = []
    for attempt in task['attempts']:
        directory = Path(attempt['directory'])
        prefix = f'attempts/{attempt["number"]}'
        entries = {dest: path for path, dest in paths(directory, prefix)}
        files.update(entries)
        # Use this export's analysis for every attempt, including relocated historical runs.
        files[prefix + '/activity.json'] = evidence_dir / str(attempt['number']) / 'activity.json'
        native = [p for p in entries if p.startswith(prefix + '/trace/') and p.endswith('.jsonl')]
        stream = prefix + '/actor-stream.jsonl'
        traces.extend(sorted(native) or ([stream] if stream in entries else []))
    summary = capture_dir / 'review-summary.json'
    capture = json.loads(summary.read_text()) if summary.is_file() else {
        'mode': 'none', 'result': 'unavailable', 'views': {}, 'error': '本次审阅未运行部署截图。'}
    desc = {'id': name, 'status': task['status'], 'start': task['start_script'],
            'source': source_record.get('source_url', ''), 'variant': source_record.get('variant', ''),
            'attempts': task['attempts'], 'traces': traces, 'capture': capture}
    with tempfile.TemporaryFile(dir=output.parent) as binary:
        with zipfile.ZipFile(binary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            for dest, path in sorted(files.items()):
                zip_entry(archive, path, dest)
        write_html(binary, output, desc)
    return capture


def screenshot(task, out, cmd, image, script):
    out.parent.mkdir(parents=True, exist_ok=True)
    # Publish only images from this launch, including partial or failed deployments.
    with tempfile.TemporaryDirectory(dir=out.parent, prefix='.capture-') as temp:
        pending = Path(temp) / 'capture'
        pending.mkdir()
        with tempfile.TemporaryDirectory(prefix='rollout-review-') as tmp:
            workspace = Path(tmp) / 'workspace'
            source = Path(task['workspace'])
            if source.is_dir():
                shutil.copytree(source, workspace, symlinks=True)
            else:
                workspace.mkdir()
            with (pending / 'container.log').open('wb') as log:
                args = [*cmd, 'run', '--rm', '--pull=never', '--network', 'none',
                        '--volume', f'{workspace}:/workspace:rw', '--volume', f'{pending}:/capture-output:rw',
                        '--volume', f'{HERE / "capture_site.py"}:/capture_site.py:ro',
                        '--volume', f'{script.resolve()}:/capture_browser.py:ro',
                        image, 'python', '/capture_site.py']
                try:
                    subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, timeout=240, check=True)
                except (OSError, subprocess.SubprocessError) as exc:
                    log.write(f'\n{exc}\n'.encode())
        summary = pending / 'review-summary.json'
        if not summary.is_file():
            write_json(summary, {'mode': 'none', 'result': 'unavailable', 'views': {},
                                 'error': '审阅容器未完成截图，请检查 container.log。'})
        old = Path(temp) / 'previous'
        if out.exists():
            out.rename(old)
        try:
            pending.rename(out)
        except OSError:
            if old.exists():
                old.rename(out)
            raise


def capture_complete(directory):
    summary = directory / 'review-summary.json'
    if not summary.is_file():
        return False
    report = json.loads(summary.read_text())
    if report['result'] == 'captured':
        return all((directory / name).is_file() for name in ('capture.json', 'desktop.png', 'tablet.png', 'mobile.png'))
    # Failed and partial deployments are also terminal review evidence.
    return report['result'] in ('unavailable', 'partial') and all(
        (directory / (name + '.png')).is_file() for name in report['views'])


def export(args):
    out, results = args.output.resolve(), args.results.resolve(strict=True)
    out.mkdir(parents=True, exist_ok=True)
    tasks = collect(results, args.model, args.task)
    known, dependencies = capabilities(args.skills)
    engine = os.environ.get('V2W_CONTAINER_ENGINE', 'podman')
    binary = args.podman or os.environ.get('V2W_CONTAINER_BIN') or engine
    if engine not in ('docker', 'podman'):
        raise ValueError('V2W_CONTAINER_ENGINE must be docker or podman')
    cmd = podman_command(args.podman_dir, binary) if engine == 'podman' else [binary]
    capture_tasks = {t['id'] for t in tasks if args.capture and (
        not args.evidence_only or not capture_complete(out / 'review-captures' / t['id']))}
    if capture_tasks:
        if not args.image:
            raise ValueError('--capture requires --image or V2W_SANDBOX_IMAGE')
        check_image = ['image', 'exists'] if engine == 'podman' else ['image', 'inspect']
        if subprocess.run([*cmd, *check_image, args.image], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode:
            if not args.image_archive:
                raise ValueError(f'Load {args.image} into the selected Podman storage or supply --image-archive')
            subprocess.run([*cmd, 'load', '-i', str(args.image_archive)], check=True)
    output = out / 'review-by-task'
    if not args.evidence_only:
        output.mkdir(exist_ok=True)
    for task in tasks:
        name = task['id']
        evidence_dir = out / 'review-evidence' / name
        captures = out / 'review-captures' / name
        if name in capture_tasks:
            screenshot(task, captures, cmd, args.image, args.capture_script)
        if args.evidence_only and (evidence_dir / 'activity.json').is_file():
            continue
        attempts = []
        total_tools, total_tokens = Counter(), Counter()
        clock = 0.0
        for entry in task['attempts']:
            evidence = analyze_attempt(Path(entry['directory']), known, dependencies)
            dest = evidence_dir / str(entry['number']) / 'activity.json'
            write_json(dest, evidence)
            counts = evidence['tool_call_counts']
            total_tools.update(counts)
            clock += entry.get('actor_seconds') or 0
            total_tokens.update({key: value for key, value in entry['usage']['tokens'].items()
                                 if key.endswith('_tokens') and isinstance(value, int)})
            attempts.append({'number': entry['number'], 'evidence': str(dest.relative_to(out)),
                             'tool_call_counts': counts, 'tool_error_count': len(evidence['tool_errors']),
                             'helper_file_count': len({row['file'] for row in evidence['helper_file_edits']}),
                             'inline_helper_counts': dict(Counter(row['operation'] for row in evidence['inline_helper_operations'])),
                             'repeated_commands': evidence['repeated_commands'],
                             'skill_calls': evidence['skill_calls'], 'instruction_reads': evidence['instruction_reads'],
                             'skill_script_calls': evidence['skill_script_calls'],
                             'possible_skill_script_calls': evidence['possible_skill_script_calls'],
                             'external_tool_calls': evidence['external_tool_calls'],
                             'external_search_requests': evidence['external_search_requests'],
                             'external_access': evidence['external_access'],
                             'passive_network': evidence['passive_network']})
        activity = {'id': name, 'status': task['status'], 'attempts': attempts}
        stats = {'id': name, 'status': task['status'], 'attempts': len(attempts),
                 'actor_seconds': round(clock, 3), 'observed_tokens': dict(total_tokens),
                 'tool_call_counts': dict(total_tools)}
        stats.update(tool_error_count=sum(a['tool_error_count'] for a in attempts),
                     skill_invocations=sum(len(a['skill_calls']) for a in attempts),
                     external_url_requests=sum(len(a['external_tool_calls']) for a in attempts))
        write_json(evidence_dir / 'statistics.json', stats)
        write_json(evidence_dir / 'task-report.json', task)
        write_json(evidence_dir / 'activity.json', activity)
        if args.evidence_only:
            continue
        package = output / (name + '.html')
        capture = pack(task, args.inputs, package, captures, evidence_dir)
        print(f'{package}: {capture["mode"]}, {capture["result"]}', flush=True)
    if args.evidence_only:
        return
    # Keep prior per-task exports when regenerating just one task.
    projects = json.loads((results / '_control/state.json').read_text())['projects']
    published = [out / 'review-evidence' / name for name in projects if (output / (name + '.html')).is_file()]
    def rows(filename):
        return [json.loads((folder / filename).read_text()) for folder in published]

    statistics = rows('statistics.json')
    tokens, calls = Counter(), Counter()
    for row in statistics:
        tokens.update(row['observed_tokens'])
        calls.update(row['tool_call_counts'])
    write_json(out / 'activity.json', rows('activity.json'))
    write_json(out / 'report.json', rows('task-report.json'))
    write_json(out / 'statistics.json', {
        'statuses': dict(Counter(t['status'] for t in statistics)),
        'actor_seconds': round(sum(t['actor_seconds'] for t in statistics), 3),
        'observed_tokens': dict(tokens), 'tool_call_counts': dict(calls), 'tasks': statistics})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--results', required=True, type=Path)
    p.add_argument('--inputs', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--model', required=True)
    p.add_argument('--skills', type=Path, help='Capability directory used in these rollouts')
    p.add_argument('--task', action='append')
    p.add_argument('--capture', action='store_true', help='Deploy each saved workspace and take fresh screenshots')
    p.add_argument('--evidence-only', action='store_true', help='Fill missing per-task evidence without packaging HTML')
    p.add_argument('--image', default=os.environ.get('V2W_SANDBOX_IMAGE'))
    p.add_argument('--image-archive', type=Path)
    p.add_argument('--capture-script', type=Path, default=HERE / 'capture_browser.py')
    p.add_argument('--podman-dir', type=Path)
    p.add_argument('--podman', help='Override the configured container executable')
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / '.review.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        export(args)


if __name__ == '__main__':
    main()
