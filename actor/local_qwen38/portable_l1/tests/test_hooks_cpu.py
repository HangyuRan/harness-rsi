"""Exercise native Claude Code hooks against a loopback-only scripted model.

Run with the site's benchmark Python and a preloaded Actor image. The default
Podman root and runroot use /tmp/harness-rsi-<uid>. Print the observed hook I/O
and follow-up API content, then discard the temporary H, workspace and traces.
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from sse_fixture import API

PORTABLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PORTABLE.parents[1]))
from vision2web.core.utils import build_claude_code_env, docker_env_flags

DENIED = 'touch /workspace/denied-marker'
ALLOWED = 'printf allowed-tool-output'
DENY_REASON = 'CPU pre-hook denied this marker'
POST_CONTEXT = 'CPU post-hook observed allowed output'
STOP_REASON = 'CPU stop-hook requests another turn'
PROBES = {
    'PreToolUse': """if payload['tool_input']['command'] == %r:
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
          'permissionDecision': 'deny', 'permissionDecisionReason': %r}}))
""" % (DENIED, DENY_REASON),
    'PostToolUse': """print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse',
      'additionalContext': %r}}))
""" % POST_CONTEXT,
    'Stop': f"""if not payload['stop_hook_active']:
    print({STOP_REASON!r}, file=sys.stderr)
    sys.exit(2)
"""}

# Record both streams and the exit status outside the probe process, then relay
# them to Claude unchanged. The writable log lives in the fixture's /tmp mount.
RECORDER = """import json
import subprocess
import sys

data = sys.stdin.buffer.read()
p = subprocess.run([sys.executable, sys.argv[1]],
                   input=data, capture_output=True)
record = dict(stdin=json.loads(data), stdout=p.stdout.decode(),
              stderr=p.stderr.decode(), exit=p.returncode)
with open('/tmp/hook-io.jsonl', 'a') as f:
    f.write(json.dumps(record) + '\\n')
sys.stdout.buffer.write(p.stdout)
sys.stderr.buffer.write(p.stderr)
sys.exit(p.returncode)
"""


class HookAPI(API):
    def response_block(self, request):
        if not any(tool['name'] == 'Bash' for tool in request.get('tools', [])):
            return {'type': 'text', 'text': 'CPU fixture'}
        turns = self.server.turns
        turns.append(request['messages'][-1])
        if len(turns) <= 2:
            command = (DENIED, ALLOWED)[len(turns) - 1]
            return {'type': 'tool_use', 'id': f'toolu_hook_{len(turns)}',
                    'name': 'Bash', 'input': {'command': command}}
        return {'type': 'text', 'text': 'First stop' if len(turns) == 3 else 'Final stop'}


def run(root):
    h = root / 'H'
    workspace = root / 'workspace'
    for directory in [h / 'hooks', h / 'capabilities', workspace,
                      root / 'tmp', root / 'trace', root / 'file-history']:
        directory.mkdir(parents=True)
    (h / 'orchestrator.md').write_text('# CPU hook fixture\n')
    (h / 'hooks/record.py').write_text(RECORDER)
    groups = {}
    for event, probe in PROBES.items():
        (h / 'hooks' / f'{event}.py').write_text('import json, sys\npayload = json.load(sys.stdin)\n' + probe)
        command = f'python3 /workspace/.claude/hooks/record.py /workspace/.claude/hooks/{event}.py'
        group = {'hooks': [{'type': 'command', 'command': command, 'timeout': 5}]}
        if event != 'Stop':
            group['matcher'] = 'Bash'
        groups[event] = [group]
    (h / 'settings.json').write_text(json.dumps({'hooks': groups}))

    podman = Path('/tmp') / f'harness-rsi-{os.getuid()}'
    env = dict(os.environ, V2W_CONTAINER_ENGINE='podman', V2W_CONTAINER_BIN=shutil.which('podman'),
               V2W_BIND_WORKSPACE=str(workspace), V2W_STREAM_LOG_DIR=str(root),
               V2W_BIND_TRACE=str(root / 'trace'), V2W_H0_DIR=str(h), V2W_H_PIP_CACHE='')
    env.setdefault('V2W_PODMAN_ROOT', str(podman / 'storage'))
    env.setdefault('V2W_PODMAN_RUNROOT', str(podman / 'run'))

    def docker(*args, **options):
        return subprocess.run([str(PORTABLE / 'bin/docker'), *args], env=env, text=True,
                              capture_output=True, timeout=120, **options)

    def checked(*args):
        result = docker(*args)
        assert result.returncode == 0, (args, result.stderr)
        return result.stdout.strip()

    image = env.get('V2W_SANDBOX_IMAGE', 'localhost/vision2web-sandbox:arm64')
    container = checked('create', '--pull=never', image, 'sleep', 'infinity')
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), HookAPI) as server:
        server.turns = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            checked('start', container)
            version = checked('exec', container, 'claude', '--version')
            assert version == '2.1.221 (Claude Code)', version
            endpoint = f'http://10.0.2.2:{server.server_port}'
            flags = docker_env_flags(build_claude_code_env(endpoint, 'local-fixture', 'Qwen3.8-27B'))
            result = docker('exec', '-w', '/workspace', *flags, container, 'claude', '--print',
                            '--dangerously-skip-permissions', 'Run the local hook fixture.')
            assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
            assert not (workspace / 'denied-marker').exists(), 'Denied Bash command executed'
            mounts = {m['Destination']: m for m in json.loads(checked('inspect', container))[0]['Mounts']}
            for destination, source in [('/root/.claude/settings.json', h / 'settings.json'),
                                        ('/workspace/.claude/hooks', h / 'hooks'),
                                        ('/root/.claude/CLAUDE.md', PORTABLE / 'runtime-claude.md')]:
                assert mounts[destination]['Source'] == str(source) and not mounts[destination]['RW']
            assert mounts['/root/.claude/projects']['RW'] and list((root / 'trace').rglob('*.jsonl'))
        finally:
            checked('rm', '-f', container)
            server.shutdown()
            thread.join()

    io = [json.loads(line) for line in (root / 'tmp/hook-io.jsonl').read_text().splitlines()]
    assert [(entry['stdin']['hook_event_name'], entry['exit']) for entry in io] == [
        ('PreToolUse', 0), ('PreToolUse', 0), ('PostToolUse', 0), ('Stop', 2), ('Stop', 0)], io
    for entry in io:
        data = entry['stdin']
        assert data['session_id'] and data['transcript_path'] and data['cwd'] == '/workspace'
        assert data['permission_mode'] == 'bypassPermissions'
    for entry, command, tool_id in zip(io, [DENIED, ALLOWED, ALLOWED],
                                       ['toolu_hook_1', 'toolu_hook_2', 'toolu_hook_2']):
        assert entry['stdin']['tool_name'] == 'Bash' and entry['stdin']['tool_use_id'] == tool_id
        assert entry['stdin']['tool_input']['command'] == command
    assert io[2]['stdin']['tool_response']['stdout'] == 'allowed-tool-output'
    assert [entry['stdin']['stop_hook_active'] for entry in io[3:]] == [False, True]
    assert [entry['stderr'] for entry in io] == ['', '', '', STOP_REASON + '\n', '']
    assert json.loads(io[0]['stdout'])['hookSpecificOutput']['permissionDecisionReason'] == DENY_REASON
    assert json.loads(io[2]['stdout'])['hookSpecificOutput']['additionalContext'] == POST_CONTEXT
    assert [io[i]['stdout'] for i in (1, 3, 4)] == ['', '', '']
    assert len(server.turns) == 4, server.turns[1:]
    denied, allowed, resumed = [turn['content'] for turn in server.turns[1:]]
    denied_result, = [c for c in denied if c.get('type') == 'tool_result']
    assert denied_result['tool_use_id'] == 'toolu_hook_1' and denied_result['is_error']
    assert denied_result['content'] == DENY_REASON
    allowed_result, = [c for c in allowed if c.get('type') == 'tool_result']
    assert allowed_result['tool_use_id'] == 'toolu_hook_2' and not allowed_result.get('is_error')
    assert allowed_result['content'] == 'allowed-tool-output'
    assert any(POST_CONTEXT in block.get('text', '') for block in allowed)
    assert any(STOP_REASON in block.get('text', '') for block in resumed)
    assert result.stdout == 'Final stop\n'
    print(json.dumps(dict(version=version, hook_io=io, followup_messages=server.turns[1:],
                          claude_exit=result.returncode, claude_stdout=result.stdout,
                          cli_stderr=result.stderr, denied_marker_exists=False), indent=2))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='v2w-hook-cpu-', dir='/tmp') as temp:
        run(Path(temp))
