"""Extract auditable Skill, script and network evidence from each Actor attempt."""
from collections import Counter, defaultdict
import ipaddress
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

SKILL_PATH = r"""(?:^|[/\s"'=])\.claude/skills/([\w-]+)"""
SKILL_DOC = re.compile(SKILL_PATH + r'/(?:SKILL\.md|contract\.json)\b')
SKILL_ROOT = re.compile(SKILL_PATH + r"""(?=$|[/\s"';])""")
URL = re.compile(r'https?://[^\s"<>\\]+')
WEB_USE = re.compile(r'\b(curl|wget|playwright-cli|requests\.(?:get|post)|urlopen|(?:page|browser)\.goto|fetch)\b')
EXECUTE = re.compile(r'\bpython(?:[23](?:\.\d+)?)?\s+|(?:^|[;&]\s*)\./')
AUTHOR = re.compile(r'(?:\bcat\b[^\n]*>|(?:^|\n)\s*(?:Path|open)\(|(?:^|\n)\s*(?:def |import |from ).*(?:playwright|PIL|fontTools))')
PYTHON_HEREDOC = re.compile(r'\bpython[23]?(?:\.\d+)?\s+(?:-\s*)?<<')
SOURCE_EXTENSIONS = {'.py', '.sh', '.js', '.mjs', '.cjs'}
DNS = re.compile(r'\b(?:A|AAAA|HTTPS|SVCB)\?\s+([^\s]+)')
SYN_ACK = re.compile(r'\bIP6? ([\d.a-fA-F:]+)\.(?:80|443) > .*Flags \[S\.\]')


def public_url(value):
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return False
    if not host or host.lower().endswith(('.localhost', '.internal', '.local')) or ('.' not in host and ':' not in host):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def bash_evidence(command, known):
    docs = sorted(set(SKILL_DOC.findall(command))) if re.search(r'\b(cat|sed|head|tail|awk|less)\s', command) else []
    roots = set(SKILL_ROOT.findall(command))
    actual, unclear = set(), set()
    for line in command.splitlines():
        if not EXECUTE.search(line):
            continue
        for script, cap in known.items():
            if not re.search(r'(?<![\w-])' + re.escape(script) + r'(?![\w-])', line):
                continue
            if re.search(r'/skills/' + re.escape(cap) + r'/scripts/' + re.escape(script), line):
                actual.add(cap)
            elif cap in roots and re.search(r"""\$\{?\w+\}?["']?/scripts/""" + re.escape(script), line):
                actual.add(cap)
            else:
                unclear.add(cap)
    return docs, sorted(actual), sorted(unclear - actual)


def inline_helper_operations(command):
    if not PYTHON_HEREDOC.search(command):
        return []
    operations = []
    if 'playwright' in command and '.screenshot(' in command:
        operations.append('browser screenshot')
    if 'PIL' in command and re.search(r'ImageChops|\.(crop|getbbox|getpixel)\(', command):
        operations.append('image crop or pixel measurement')
    if ('ImageFont' in command and re.search(r'\.(getbbox|getlength|textlength)\(', command)
            or 'measureText(' in command):
        operations.append('typography measurement')
    return operations


def capabilities(skills=None):
    known, dependencies = {}, {}
    if skills is None:
        return known, dependencies
    if not skills.is_dir():
        raise ValueError(f'Skills directory not found: {skills}')
    for path in sorted(skills.glob('*/contract.json')):
        contract = json.loads(path.read_text())
        cap = contract['id']
        dependencies[cap] = contract.get('dependencies', [])
        for interface in contract.get('interfaces', []):
            entry = interface.get('entrypoint')
            if entry:
                known[Path(entry).name] = cap
    return known, dependencies


def native_files(directory):
    trace = sorted((directory / 'trace').rglob('*.jsonl'))
    if trace:
        return trace
    return [directory / 'actor-stream.jsonl']


def native_messages(file):
    if not file.is_file():
        return
    with file.open(errors='replace') as stream:
        for number, line in enumerate(stream, 1):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get('type') in {'assistant', 'user'}:
                yield number, event


def analyze_attempt(directory, known, dependencies):
    result = defaultdict(list)
    commands = defaultdict(list)
    calls = {}
    evidence_calls = set()
    timestamps = []
    seen_events = set()
    for file in native_files(directory):
        for number, event in native_messages(file):
            uid = event.get('uuid')
            if uid and uid in seen_events:
                continue
            if uid:
                seen_events.add(uid)
            ref = f'{file.relative_to(directory)}:{number}'
            if event.get('timestamp'):
                timestamps.append(event['timestamp'])
            msg = event.get('message')
            blocks = msg.get('content') if isinstance(msg, dict) else None
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_result':
                    call = calls.get(block.get('tool_use_id'))
                    if call:
                        call['result'] = ref
                        call['error_reported'] = bool(block.get('is_error'))
                        if block.get('tool_use_id') in evidence_calls:
                            content = block.get('content', '')
                            if isinstance(content, list):
                                content = '\n'.join(item.get('text', '') for item in content
                                                    if isinstance(item, dict) and item.get('type') == 'text')
                            call['result_excerpt'] = str(content)[:650]
                        if block.get('is_error'):
                            result['tool_errors'].append({
                                'tool': call['tool'], 'call': call['call'], 'result': ref,
                                'excerpt': str(block.get('content', ''))[:360],
                            })
                    continue
                if block.get('type') != 'tool_use':
                    continue
                tool = block.get('name', '')
                args = block.get('input') or {}
                if block.get('id') and block['id'] in calls:
                    continue
                call = {'tool': tool, 'call': ref}
                if block.get('id'):
                    calls[block['id']] = call
                if tool == 'Skill':
                    result['skill_calls'].append({**call, 'skill': args.get('skill'), 'id': block.get('id')})
                if tool == 'Read':
                    cap = SKILL_DOC.search(args.get('file_path', ''))
                    if cap:
                        result['instruction_reads'].append({**call, 'capability': cap.group(1), 'file': args['file_path'], 'id': block.get('id')})
                if tool in {'Write', 'Edit', 'MultiEdit'}:
                    target = args.get('file_path', '')
                    if Path(target).suffix in SOURCE_EXTENSIONS and (
                            target.startswith('/tmp/') or re.search(r'(?:shot|screen|compar|analy[sz]|crop|inspect|measure|capture|check|verify)', Path(target).name, re.I)):
                        result['helper_file_edits'].append({**call, 'file': target})
                command = args.get('command', '') if tool == 'Bash' else ''
                if tool == 'Bash' and command:
                    docs, scripts, unclear = bash_evidence(command, known)
                    if scripts or unclear:
                        evidence_calls.add(block.get('id'))
                    for kind, values in (('instruction_reads', docs), ('skill_script_calls', scripts), ('possible_skill_script_calls', unclear)):
                        for cap in values:
                            result[kind].append({**call, 'capability': cap, 'command': command[:1600],
                                                 'declared_dependencies': dependencies.get(cap, []), 'id': block.get('id')})
                    if AUTHOR.search(command):
                        result['helper_commands'].append({**call, 'command': command[:700]})
                    for operation in inline_helper_operations(command):
                        result['inline_helper_operations'].append({
                            **call, 'operation': operation, 'command': command[:900],
                        })
                    if len(command) < 2000:
                        commands[' '.join(command.split())].append(ref)
                navigation = command if WEB_USE.search(command) else ''
                if tool in {'WebFetch', 'WebSearch'} or any(word in tool.lower() for word in ('navigate', 'visit', 'goto')):
                    navigation = args.get('url', '') or args.get('query', '')
                if tool == 'WebSearch':
                    result['external_search_requests'].append({**call, 'query': args.get('query', ''), 'id': block.get('id')})
                    evidence_calls.add(block.get('id'))
                for url in dict.fromkeys(u.rstrip(".,;)'") for u in URL.findall(navigation)):
                    if public_url(url):
                        result['external_tool_calls'].append({**call, 'url': url, 'id': block.get('id')})
                        evidence_calls.add(block.get('id'))

    for rows in result.values():
        for row in rows:
            tool_id = row.pop('id', None)
            if tool_id and tool_id in calls:
                row.update(calls[tool_id])
    result['repeated_commands'] = sorted(
        ({'count': len(refs), 'command': command[:700], 'first': refs[0], 'last': refs[-1]}
         for command, refs in commands.items() if len(refs) >= 3),
        key=lambda record: (-record['count'], record['command']))[:25]
    result['tool_call_counts'] = dict(Counter(call['tool'] for call in calls.values()))
    log = directory / 'external-network.log'
    phases = defaultdict(lambda: {'dns_queries': Counter(), 'public_syn_ack': Counter()})
    listening = False
    if log.is_file():
        first = min(timestamps, default='').replace('T', ' ')[:19]
        with log.open(errors='replace') as stream:
            for line in stream:
                listening |= 'listening on ' in line
                phase = 'before_first_actor_event' if first and line[:19] < first else 'actor_window_or_unknown'
                query = DNS.search(line)
                if query:
                    phases[phase]['dns_queries'][query.group(1).rstrip('.')] += 1
                syn_ack = SYN_ACK.search(line)
                if syn_ack:
                    ip = syn_ack.group(1)
                    if ipaddress.ip_address(ip).is_global:
                        phases[phase]['public_syn_ack'][ip] += 1
    result['passive_network'] = {'log': log.name if log.is_file() else None,
                                 'phases': phases, 'listening_observed': listening,
                                 'scope': 'Container DNS and web-port connection metadata. A DNS query is not an HTTP request. A public SYN-ACK identifies an IP and does not prove a domain, path or response.'}
    observed = phases.get('actor_window_or_unknown', {})
    public_dns = sorted(name for name in observed.get('dns_queries', {}) if public_url('https://' + name))
    requests = result['external_tool_calls']
    searches = result['external_search_requests']
    if requests or searches:
        verdict = 'external_tool_request_recorded'
    elif observed.get('public_syn_ack'):
        verdict = 'public_connection_observed'
    elif public_dns:
        verdict = 'dns_query_observed'
    elif listening:
        verdict = 'no_external_activity_observed'
    else:
        verdict = 'no_passive_observation'
    result['external_access'] = {
        'observation': verdict,
        'requested_urls': sorted({row['url'] for row in requests}),
        'search_queries': sorted({row['query'] for row in searches}),
        'actor_window_public_dns': public_dns,
        'actor_window_public_replies': sorted(observed.get('public_syn_ack', {})),
        'passive_monitor_attached': listening,
    }
    return result
