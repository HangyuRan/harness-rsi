"""Observe DNS and web-port metadata in the running Actor containers."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

FILTER = ('port 53 or (tcp and (port 80 or port 443) and '
          'tcp[tcpflags] & (tcp-syn|tcp-rst) != 0) or (udp dst port 443)')
stopping = False


def stop(*_):
    global stopping
    stopping = True


def read(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def podman_command(directory=None, binary='podman'):
    flags = []
    if directory:
        flags = ['--root', str(directory / 'storage'), '--runroot', str(directory / 'run'),
                 '--storage-driver', 'vfs']
    return [binary, *flags]


def podman(cmd, *args):
    return subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=12)


def monitor(args):
    cmd = podman_command(args.podman_dir, args.podman)
    tcpdump = shutil.which('tcpdump')
    nsenter = shutil.which('nsenter')
    if not tcpdump or not nsenter:
        raise RuntimeError('tcpdump and nsenter are required for passive observations')
    podman(cmd, 'ps', '-q').check_returncode()
    if args.ready_file:
        args.ready_file.parent.mkdir(parents=True, exist_ok=True)
        args.ready_file.write_text(f'{os.getpid()}\n')
    captures = {}
    try:
        while not stopping:
            state = read(args.results / '_control/state.json').get('projects', {})
            if state and all(record['status'] in {'success', 'failed', 'timeout'} for record in state.values()):
                break
            active = {name: record for name, record in state.items()
                      if record['status'] == 'running' and record['attempts']}
            if active:
                listing = podman(cmd, 'ps', '--format', '{{.ID}} {{.Names}}')
                listing.check_returncode()
                for line in listing.stdout.splitlines():
                    identifier, name = line.split(maxsplit=1)
                    task = next((task for task in active
                                 if name.startswith(f'webpage_{task}_claude_code_{args.model}-')), None)
                    if not task or identifier in captures:
                        continue
                    pid = podman(cmd, 'inspect', '-f', '{{.State.Pid}}', identifier).stdout.strip()
                    if not pid.isdigit() or int(pid) <= 1:
                        continue
                    attempt = active[task]['attempts'][-1]
                    target = args.results / '_control/attempts' / task / str(int(attempt['number'])) / 'external-network.log'
                    with target.open('ab') as log:
                        stamp = time.strftime('%FT%TZ', time.gmtime())
                        log.write(f'[{stamp}] {name} {identifier}\n'.encode())
                        log.flush()
                        captures[identifier] = subprocess.Popen(
                            [*cmd, 'unshare', nsenter, '-t', pid, '-n', '--', tcpdump,
                             '-nn', '-p', '-l', '-tttt', '-i', args.interface, FILTER],
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                            env={**os.environ, 'TZ': 'UTC'})
                    print(f'{name}: {target}', flush=True)
            time.sleep(1)
    finally:
        for proc in captures.values():
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        for proc in captures.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--podman-dir', type=Path)
    parser.add_argument('--podman', default=os.environ.get('V2W_CONTAINER_BIN') or 'podman')
    parser.add_argument('--ready-file', type=Path)
    parser.add_argument('--interface', default='tap0')
    args = parser.parse_args()
    os.environ.setdefault('GOMAXPROCS', '2')
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    monitor(args)


if __name__ == '__main__':
    main()
