"""Fixed command-line entry points for the Harness RSI experiments (Python 3.11+)."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from data.prepare import DEFAULT_CONFIG, batch_ids, load_protocol
from review.report import TERMINAL, write_json

ROOT = Path(__file__).resolve().parent
ACTOR = ROOT / 'actor'
PORTABLE = ACTOR / 'local_qwen38/portable_l1'
PROMPTS = ACTOR / 'vision2web/inference/prompts.py'
PROPOSER = ROOT / 'proposer/runner.py'


def load(path):
    return json.loads(Path(path).read_text())


def json_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + '\n'


def path_from(base, value):
    # Keep virtualenv Python symlinks intact.
    value = str(value).replace('{uid}', str(os.getuid()))
    return Path(os.path.abspath(base / Path(value).expanduser()))


def freeze(path, content):
    """Publish a complete input once; never rewrite the inputs of an earlier run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
        tmp.write(content.encode())
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != temporary.read_bytes():
                raise ValueError(f'Run inputs differ at {path}. Choose another experiment name or output root.')
    finally:
        temporary.unlink()


def names(path):
    values = [v.strip() for v in path.read_text().splitlines() if v.strip() and not v.startswith('#')]
    if not values or len(values) != len(set(values)) or any(not re.fullmatch(r'[\w.-]+', v) or v in {'.','..'} for v in values):
        raise ValueError(f'Expected unique task identifiers in {path}')
    return values


def actor_complete(report, ids):
    if not report.is_file():
        return False
    rows = load(report)
    return (len(rows) == len(ids) and {row['id'] for row in rows} == set(ids)
            and all(row['status'] in TERMINAL for row in rows))


def recorded_job(path):
    job = path.read_text().strip().split(';')[0]
    if not job.isdigit():
        raise ValueError(f'Invalid job record in {path}')
    return job


def queued_jobs():
    # Listing our jobs also works after Slurm has purged a completed job.
    return set(subprocess.check_output(['squeue', '--noheader', '--me', '--format=%A'], text=True).split())


def link_result_tree(source, target):
    """Mirror task artifacts without following links into the host or copying runtime sockets."""
    source = source.resolve(strict=True)

    def include(path):
        original = path
        if path.is_symlink():
            try:
                original = path.resolve(strict=True)
            except (FileNotFoundError, NotADirectoryError, RuntimeError):
                return False
            if not original.is_relative_to(source):
                return False
            if original.is_dir():
                return all(parent.resolve() != original for parent in path.parents)
        if original.is_dir():
            return True
        if original.is_file():
            dest = target/path.relative_to(source)
            if dest.exists() and original.samefile(dest):
                return False  # Already published before an interrupted merge.
            if original == path:
                return True
            # os.link on the source alias can hard-link the symlink inode itself.
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.link(original, dest)
        return False

    shutil.copytree(source, target, copy_function=os.link, dirs_exist_ok=True,
                    ignore=lambda folder, names: [n for n in names if not include(Path(folder)/n)])


def merge_actor_shards(shards, results, model):
    for output, ids in shards.items():
        if not actor_complete(output/'report.json', ids):
            raise RuntimeError(f'Slurm exited without a complete Actor report: {output/"report.json"}')

    projects = {}
    experiment = None
    for output, ids in shards.items():
        manifest = load(output/'_control/experiment.json')
        if manifest.pop('projects') != ids or (experiment is not None and manifest != experiment):
            raise ValueError(f'Inconsistent Actor experiment in {output}')
        experiment = manifest
        state = load(output/'_control/state.json')['projects']
        for key in ids:
            attempts = Path('_control/attempts')/key
            workspace = Path('webpage/claude_code')/model/key
            for relative in (attempts, workspace):
                link_result_tree(output/relative, results/relative)
            record = projects[key] = state[key]
            for attempt in record['attempts']:
                attempt['directory'] = str(results/attempts/str(attempt['number']))
    control = results/'_control'
    write_json(control/'state.json', {'projects': projects})
    (control/'run.lock').touch()
    write_json(control/'experiment.json', experiment | {'projects': list(projects)})


@contextmanager
def stage_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'controller.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f'A controller is already active for {directory}')
        yield


class Experiment:
    def __init__(self, options):
        self.tag = getattr(options, 'tag', None)
        if self.tag is not None:
            if options.batch is None:
                raise ValueError('--tag requires --batch')
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', self.tag):
                raise ValueError('--tag must be a safe directory name')
        self.preview = options.dry_run
        config = options.config.resolve()
        self.original_config, self.config, self.amendment = load_protocol(config)
        local = config.parent / 'site.local.json'
        site_file = options.site or (local if local.exists() else config.parent / self.config['site'])
        self.site = load(site_file)
        self.paths = {key: path_from(site_file.resolve().parent, val) for key, val in self.site['paths'].items()}
        self.site['paths'] = {key: str(val) for key, val in self.paths.items()}
        self.config_dir = config.parent
        experiment = self.config['experiment']
        if not re.fullmatch(r'[A-Za-z0-9][\w.-]*', experiment):
            raise ValueError('experiment must be a directory name')
        self.root = self.paths['output_root'] / experiment
        self.web = self.config['webuniverse']
        self.order_file = path_from(config.parent, self.web['order'])
        self.order = names(self.order_file)
        sizes = self.web['batch_sizes']
        if any(type(s) is not int or s <= 0 for s in sizes) or sum(sizes) != len(self.order):
            raise ValueError('Batch sizes must cover the frozen order exactly')
        self.judges = self.config['evaluation']
        self.prompt = runpy.run_path(str(PROMPTS))['WEBPAGE_PROMPT']

    def batch(self, n):
        return batch_ids(self.order, self.web['batch_sizes'], n)

    def storage(self, batch):
        if batch is None:
            return self.root / 'vision2web-l1'
        root = self.root / 'comparisons' / self.tag if self.tag else self.root
        return root / f'round-{batch:02}'

    def judge_profile(self, profile):
        profile = profile or self.judges['default_profile']
        if profile not in self.judges['profiles']:
            raise ValueError(f'Unknown evaluation profile: {profile}')
        return profile

    def evolution_dir(self, number):
        if not 2 <= number <= len(self.web['batch_sizes']):
            raise ValueError('Evolution requires a configured experience round numbered 2 or later')
        return self.root/'evolution'/f'round-{number:02}'

    def stage_directory(self, options):
        if options.action == 'evolve':
            return self.evolution_dir(options.round)
        if options.action in ('round', 'prepare', 'review', 'evaluate') and options.batch is not None:
            self.batch(options.batch)
            if options.action == 'evaluate' and not self.tag:
                return self.storage(options.batch) / f'evaluation-{self.judge_profile(options.profile)}'
            if self.tag or options.batch >= 3:
                return self.storage(options.batch)
        return self.root

    def inputs(self, batch):
        if batch is None:
            return names(path_from(self.config_dir, self.config['vision2web']['tasks']))
        return self.batch(batch)

    def h(self, batch, override=None, no_h=False):
        if no_h:
            return None
        if override and str(override) not in ('@bootstrap', '@evolution'):
            return Path(override).resolve()
        if override:
            value = str(override)
        elif batch is None:
            value = self.config['vision2web']['h']
        else:
            choices = self.web['h_by_batch']
            if str(batch) not in choices:
                raise ValueError(f'Choose --h PATH or --no-h for batch {batch}, or set h_by_batch.')
            value = choices[str(batch)]
        if value == '@bootstrap':
            run = self.root/'bootstrap/run'
            if not self.preview:
                from proposer.runner import verified_library
                if not verified_library(run):
                    raise ValueError(f'No completed Bootstrap with validation for the current H0 at {run}')
            return run/'workspace/H0'
        if value == '@evolution':
            if batch is None or batch < 3:
                raise ValueError('@evolution requires an Actor round following an Evolution')
            run = self.evolution_dir(batch-1)/'run'
            if not self.preview:
                from proposer.runner import verified_library
                if not verified_library(run, mode='evolution'):
                    raise ValueError(f'No completed, validated Evolution at {run}')
            return run/'workspace/H'
        return path_from(self.config_dir, value) if value else None

    def actor_settings(self, batch):
        cfg = self.config['actor'].copy()
        if batch is None:
            return cfg | self.config['vision2web']['actor_overrides']
        return cfg

    def env(self, batch, h, judge=None):
        base, p, c = self.storage(batch), self.paths, self.site['container']
        env = {'V2W_ROOT': ACTOR, 'V2W_PYTHON': p['benchmark_python'], 'V2W_VLLM_PYTHON': p['vllm_python'],
               'V2W_MODEL_DIR': p['model_dir'], 'V2W_IMAGE_ARCHIVE': p['image_archive'],
               'V2W_API_KEY_FILE': p['vllm_key_file'], 'V2W_H_PIP_CACHE': p['pip_cache'],
               'V2W_DATASETS_DIR': base/'datasets', 'V2W_TASK_LIST': base/'tasks.txt',
               'V2W_OUTPUT': base/'results', 'V2W_CONFIG': base/'actor.json', 'V2W_H0_DIR': h or '',
               'V2W_CONTAINER_ENGINE': c['engine'], 'V2W_CONTAINER_BIN': c['binary'],
               'V2W_SANDBOX_IMAGE': c['image'], 'V2W_ACTOR_HOST': c['actor_host'],
               'V2W_ACTOR_MODEL': self.actor_settings(batch)['model'],
               'V2W_DATASET_KIND': 'vision2web' if batch is None else 'webuniverse',
               'V2W_RECORD_NETWORK': int(batch is not None and self.web['capture_network'])}
        for key, var in [('cpus','CPUS'),('memory','MEM'),('account','ACCOUNT'),('partition','PARTITION'),('qos','QOS')]:
            env['V2W_SLURM_'+var] = self.site['slurm'][key]
        if judge:
            j = self.judges['profiles'][judge]
            env.update(V2W_VISUAL_API_STYLE=j['api_style'], V2W_VISUAL_MODEL=j['model'],
                       V2W_VISUAL_BASE_URL=j['base_url'], V2W_JUDGE_WORKERS=self.judges['workers'])
            for key in ('reasoning_effort','max_output_tokens','image_detail'):
                if key in j:
                    env['V2W_VISUAL_'+key.upper()] = j[key]
        return env

    def snapshot(self, stage=None, number=None):
        if not self.preview:
            version = (ROOT/'SOURCE_VERSION').read_text().strip()
            if version.startswith('$Format') and (ROOT/'.git').exists():
                info = subprocess.run(['git','-C',str(ROOT),'rev-parse','--verify','HEAD'],
                                      capture_output=True,text=True)
                version = info.stdout.strip() if info.returncode == 0 else 'uncommitted checkout'
            if version.startswith('$Format'):
                version = 'unversioned source copy'
            freeze((stage or self.root)/'source-revision.txt', version+'\n')
            root = stage if self.tag else self.root
            freeze(root/'experiment.json', json_text(self.config if self.tag else self.original_config))
            freeze(root/'site.json', json_text(self.site))
            freeze(root/'evolution-order.txt', '\n'.join(self.order)+'\n')
            if self.amendment and number is not None and number >= self.amendment['effective_from_round']:
                first = self.amendment['effective_from_round']
                freeze(root/'amendments'/f'round-{first:02}.json', json_text(self.amendment))
                if stage != root:
                    freeze(stage/'experiment.json', json_text(self.config))

    def invocation(self, directory, command, extra_env=None, private=''):
        command = [str(c) for c in command]
        print(shlex.join(command), flush=True)
        if self.preview:
            return
        folder = directory/'commands'
        folder.mkdir(parents=True, exist_ok=True)
        started = datetime.now(timezone.utc)
        record = folder / (started.strftime('%Y%m%dT%H%M%S.%fZ-') + uuid.uuid4().hex[:6] + '.json')
        info = {'cwd':str(ROOT), 'argv':command, 'started_utc':started.isoformat()}
        record.write_text(json_text(info))
        # Never export another stage's API credentials to sbatch, Codex or a review subprocess.
        env = {k:v for k,v in os.environ.items() if not k.startswith('V2W_')}
        for key in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','CODEX_API_KEY',
                    self.config['bootstrap']['api_key_environment_variable']):
            env.pop(key, None)
        if private in ('bootstrap', 'evolution'):
            key = self.config['bootstrap']['api_key_environment_variable']
            if key in os.environ:
                env[key] = os.environ[key]
        if private in ('judge','openai-judge'):
            allowed = ['V2W_VISUAL_API_KEY']
            if private == 'openai-judge':
                allowed.append('OPENAI_API_KEY')
            for key in allowed:
                if key in os.environ:
                    env[key] = os.environ[key]
        env.update({k:str(v) for k,v in (extra_env or {}).items()})
        try:
            result = subprocess.run(command, cwd=ROOT, env=env)
            info['exit_code'] = result.returncode
            result.check_returncode()
        finally:
            info['finished_utc'] = datetime.now(timezone.utc).isoformat()
            record.write_text(json_text(info))

    def prepare(self, batch):
        base = self.storage(batch)
        ids = self.inputs(batch)
        if not self.preview:
            freeze(base/'tasks.txt', '\n'.join(ids)+'\n')
            freeze(base/'actor.json', json_text(self.actor_settings(batch)))
            freeze(base/'actor-prompt.txt', self.prompt)
        output = base/'datasets'
        if not self.preview and (output/'selected.txt').is_file() and names(output/'selected.txt') == ids:
            return
        cmd = [sys.executable, '-m', 'data.prepare']
        if batch is None:
            cmd += ['vision2web', '--source', self.paths['vision2web_dataset']/'webpage']
            for name in ids:
                cmd += ['--task', name]
        else:
            cmd += ['webuniverse','--source', self.paths['webuniverse_source'],
                    '--tasks-file',base/'tasks.txt','--order',self.order_file]
        self.invocation(base, [*cmd,'--output',output])
        if not self.preview and names(output/'selected.txt') != ids:
            raise ValueError(f'Prepared task list differs from {base}/tasks.txt')

    def site_file(self, batch, h, judge=None, *, shard=None):
        base = shard or self.storage(batch)
        path = base / ('site.env' if judge is None else f'evaluation-{judge}.env')
        if not self.preview:
            env = self.env(batch, h, judge)
            if shard:
                env.update(V2W_TASK_LIST=shard/'tasks.txt', V2W_OUTPUT=shard/'results')
            freeze(path, ''.join(f'{key}={shlex.quote(str(value))}\n' for key,value in env.items()))
        return path

    def actor(self, batch, h):
        self.prepare(batch)
        base = self.storage(batch)
        ids = self.inputs(batch)
        if not self.preview:
            if h and not (base/'h-used').exists():
                if not ((h/'orchestrator.md').is_file() and (h/'capabilities').is_dir()):
                    raise FileNotFoundError(f'Missing H in {h}')
            freeze(base/'h-source.json',json_text(str(h) if h else None))
            if h and not (base/'h-used').exists():
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    candidate = Path(tmp)/'H'
                    with_hooks = any(os.path.lexists(h/name) for name in ('settings.json', 'hooks'))
                    shutil.copytree(h, candidate, symlinks=with_hooks)
                    if with_hooks:
                        from harness.validate import validation_scripts
                        validation_scripts(candidate)
                    candidate.rename(base/'h-used')
        h = base/'h-used' if h else None
        cfg = self.actor_settings(batch)
        concurrency = (cfg['gpu_count'] // cfg['tensor_parallel_size']) * cfg['workers_per_replica']
        if batch is not None and len(ids) > concurrency:
            return self.sharded_actor(batch, h, ids, concurrency, cfg['model'])
        site = self.site_file(batch, h)
        report = base/'results/report.json'
        if not self.preview and actor_complete(report, ids):
            print(f'Using completed Actor stage {base}')
            return
        if not self.preview:
            job_file = base/'results/_control/slurm-job-id'
            if job_file.is_file():
                job = recorded_job(job_file)
                while job in queued_jobs():
                    print(f'Waiting for recorded Slurm job {job}', flush=True)
                    time.sleep(60)
                if actor_complete(report, ids):
                    return
        self.invocation(base, [PORTABLE/'submit.sh',site,'--wait'])
        if not self.preview and not actor_complete(report, ids):
            raise RuntimeError(f'Slurm exited without a complete Actor report: {report}')

    def sharded_actor(self, batch, h, ids, concurrency, model):
        base = self.storage(batch)
        results = base/'results'
        if not self.preview and actor_complete(results/'report.json', ids):
            print(f'Using completed Actor stage {base}')
            return
        shards = {}
        jobs = set()
        active = None
        for idx, start in enumerate(range(0, len(ids), concurrency), 1):
            shard = base/'shards'/f'shard-{idx:02}'
            output = shard/'results'
            shard_ids = ids[start:start + concurrency]
            shards[output] = shard_ids
            if not self.preview:
                freeze(shard/'tasks.txt', '\n'.join(shard_ids) + '\n')
            site = self.site_file(batch, h, shard=shard)
            job_file = output/'_control/slurm-job-id'
            if not self.preview:
                if job_file.is_file():
                    job = recorded_job(job_file)
                    if active is None:
                        active = queued_jobs()
                    if job in active:
                        jobs.add(job)
                        continue
                if actor_complete(output/'report.json', shard_ids):
                    continue
            self.invocation(shard, [PORTABLE/'submit.sh', site])
            if not self.preview:
                jobs.add(recorded_job(job_file))

        if not self.preview:
            while jobs and (active := jobs & queued_jobs()):
                print(f'Waiting for Slurm jobs {", ".join(sorted(active))}', flush=True)
                time.sleep(60)
            merge_actor_shards(shards, results.resolve(), model)
        self.invocation(base, [self.paths['benchmark_python'], '-m', 'review.report', '--results', results,
                               '--model', model, '--output', results/'report.json'])

    def proposer_config(self):
        return self.config['bootstrap'] | {'image':self.site['container']['image']}

    def container_env(self):
        c = self.site['container']
        env = {'V2W_CONTAINER_BIN':c['binary'], 'V2W_CONTAINER_ENGINE':c['engine'],
               'V2W_H_PIP_CACHE':self.paths['pip_cache']}
        if c['engine'] == 'podman':
            store = self.paths['cpu_container_store']
            env.update(V2W_PODMAN_ROOT=store/'storage', V2W_PODMAN_RUNROOT=store/'run')
        return env

    def bootstrap(self, inputs):
        base = self.root/'bootstrap'
        run = base/'run'
        staged = inputs.resolve() if inputs else base/'inputs'
        cfg = base/'proposer.json'
        if not self.preview:
            freeze(cfg,json_text(self.proposer_config()))
            freeze(base/'input-source.txt', str(staged)+'\n')
            if (run/'run-result.json').is_file() and load(run/'run-result.json').get('status')=='completed':
                from proposer.runner import verified_library
                if not verified_library(run):
                    raise RuntimeError(f'The saved validation does not cover the current Bootstrap output at {run}.')
                print(f'Using completed Bootstrap {run}')
                return
            if (run/'run-result.json').is_file():
                previous = base/'attempts'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
                previous.parent.mkdir(exist_ok=True)
                run.rename(previous)
            elif run.exists():
                plan = run/'launch.json'
                if (not plan.is_file() or load(plan).get('mode') != 'bootstrap'
                        or (run/'started.json').exists()):
                    raise RuntimeError(f'Bootstrap has a workspace without a terminal receipt. Check the existing process and {run} before retrying.')
        if not inputs:
            r1 = self.storage(1)
            if self.preview or not (staged/'index.json').is_file():
                self.review(1, evidence_only=True)
                self.invocation(base,[sys.executable,ROOT/'proposer/stage_inputs.py','--report',r1/'results/report.json',
                                      '--datasets',r1/'datasets','--output',staged])
        self.invocation(base,[sys.executable,PROPOSER,'--inputs',staged,'--output',run,'--config',cfg,
                              '--codex-bin',self.paths['codex_bin'],'--image-archive',self.paths['image_archive']],
                        self.container_env(), private='bootstrap')
        if not self.preview and (load(run/'run-result.json').get('status')!='completed'
                                 or not (run/'workspace/H0/orchestrator.md').is_file()):
            raise RuntimeError(f'Bootstrap did not produce a validated H0: {run}')

    def evolve(self, number, prepare_only):
        base = self.evolution_dir(number)
        run, inputs, config = base/'run', base/'inputs', base/'proposer.json'
        command = [sys.executable, PROPOSER, '--mode', 'evolution', '--inputs', inputs,
                   '--output', run, '--config', config, '--codex-bin', self.paths['codex_bin'],
                   '--image-archive', self.paths['image_archive']]
        if self.preview:
            print(f'Current H: {self.storage(number)/"h-used"}; E{number} -> {inputs/"new_experience"}')
            print(f'Memory: rounds 1..{number-1} and their prior reports -> {inputs/"memory"}')
        else:
            from proposer.stage_evolution import prepare
            from proposer.runner import verified_library
            if (run/'run-result.json').is_file():
                if not verified_library(run, mode='evolution'):
                    raise RuntimeError(f'Inspect the previous Evolution result and validation at {run}')
                print(f'Using completed Evolution {run}')
                return
            freeze(config, json_text(self.proposer_config()))
        batches = {n: self.batch(n) for n in range(1, number+1)}
        if self.preview or not inputs.exists():
            for n in batches:
                self.review(n, evidence_only=True)
        if not self.preview:
            prepare(self.root, number, inputs, batches)
        if prepare_only:
            command.append('--prepare-only')
        self.invocation(base, command, self.container_env(),
                        private='' if prepare_only else 'evolution')
        if not self.preview and not prepare_only and not verified_library(run, mode='evolution'):
            raise RuntimeError(f'Evolution did not produce a validated H: {run}')

    def evaluate(self, batch, profile, check):
        base = self.storage(batch)
        site = self.site_file(batch, self.h(None) if batch is None else None, profile)
        if not self.preview and not check:
            out = base/f'evaluation-{profile}'
            freeze(out/'judge-profile.json',json_text(self.judges['profiles'][profile]))
            freeze(out/'evaluation-prompts.py',(ACTOR/'vision2web/evaluation/prompts.py').read_text())
        endpoint = urlsplit(self.judges['profiles'][profile]['base_url'])
        credentials = 'openai-judge' if (endpoint.scheme,endpoint.hostname)==('https','api.openai.com') else 'judge'
        self.invocation(base,[PORTABLE/'evaluate.sh',site,'--input',base/'results',
                              '--output',base/f'evaluation-{profile}','--tasks',base/'tasks.txt',
                              '--check' if check else '--run'], private=credentials)

    def review(self, batch, h=None, capture=True, no_h=False, *, evidence_only=False):
        base = self.storage(batch)
        tasks = []
        if evidence_only:
            from review.export import capture_complete
            review = base/'review'
            ids = self.batch(batch)
            tasks = [name for name in ids
                     if not (review/'review-evidence'/name/'activity.json').is_file()
                     or not capture_complete(review/'review-captures'/name)]
            if not tasks:
                return
            if not self.preview:
                from proposer.stage_evolution import terminal_report
                terminal_report(base, ids)
        if (base/'h-source.json').exists():
            h = base/'h-used' if load(base/'h-source.json') else None
        elif not evidence_only:
            h = self.h(batch, h, no_h)
        cmd = [self.paths['benchmark_python'],'-m','review.export','--results',base/'results',
               '--inputs',base/'datasets','--model',self.actor_settings(batch)['model'],'--output',base/'review']
        if h:
            cmd += ['--skills',h/'capabilities']
        if evidence_only:
            cmd.append('--evidence-only')
            for name in tasks:
                cmd += ['--task', name]
        if evidence_only or (capture and self.config['review']['capture_deployment']):
            cmd += ['--capture','--image',self.site['container']['image'],'--image-archive',self.paths['image_archive']]
            if self.site['container']['engine'] == 'podman':
                cmd += ['--podman-dir',self.paths['cpu_container_store']]
        self.invocation(base,cmd,self.container_env())

    def validate(self, h, output, fixture, script):
        out = output.resolve()
        cfg = self.root/'bootstrap/proposer.json'
        if not self.preview:
            freeze(cfg,json_text(self.proposer_config()))
        cmd = [sys.executable,ROOT/'harness/validate.py','--config',cfg,'--h',h.resolve(),'--output',out,
               '--image-archive',self.paths['image_archive']]
        if fixture: cmd += ['--fixture',fixture.resolve()]
        if script: cmd += ['--script',script]
        self.invocation(self.root/'validation-commands', cmd, self.container_env())

    def setup(self, target):
        path = self.root/'setup/site.env'
        env = self.env(None,None)
        env['V2W_DATASETS_DIR'] = self.paths['vision2web_dataset']
        if not self.preview:
            freeze(path,''.join(f'{k}={shlex.quote(str(v))}\n' for k,v in env.items()))
        self.invocation(path.parent,[PORTABLE/'setup.sh',path,target])


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--site', type=Path, help='Deployment JSON; defaults to adjacent site.local.json or configured site')
    parser.add_argument('--dry-run', action='store_true', help='Print component invocations without writing files or launching services')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('config', help='Show effective protocol, data locations and deployment parameters')
    setup = commands.add_parser('setup', help='Use the existing environment and data preparation scripts')
    setup.add_argument('target', choices=['benchmark','vllm','image','model','data','all'])
    prepare = commands.add_parser('prepare', help='Stage the inputs, task list and exact Actor prompt')
    run = commands.add_parser('round', help='Run one WebUniverse batch and wait for its artifacts')
    run.add_argument('--batch', type=int, required=True)
    vision = commands.add_parser('vision2web', help='Submit the configured Vision2Web L1 task list and wait')
    bootstrap = commands.add_parser('bootstrap', help='Run the isolated Proposer using Round 1 or a specified staged experience')
    bootstrap.add_argument('--inputs',type=Path)
    evolve = commands.add_parser('evolve', help='Evolve the H used in a completed WebUniverse round')
    evolve.add_argument('--round', type=int, required=True, help='Latest experience round')
    evolve.add_argument('--prepare-only', action='store_true', help='Prepare inputs and workspace for review')
    evolve.add_argument('--dry-run', action='store_true', default=argparse.SUPPRESS, help='Preview without writing files')
    evaluate = commands.add_parser('evaluate', help='Evaluate Vision2Web results (default) or a WebUniverse batch')
    evaluate.add_argument('--profile', help='Judge profile from config')
    evaluate.add_argument('--check', action='store_true', help='Inspect inputs without launching the judge')
    review = commands.add_parser('review', help='Create one standalone HTML review per task')
    for sub in (prepare,review,evaluate):
        selection = sub.add_mutually_exclusive_group(required=sub is not evaluate)
        selection.add_argument('--batch',type=int)
        selection.add_argument('--vision2web', action='store_true')
    review.add_argument('--skip-capture', action='store_true')
    for sub in (run,evaluate,review):
        sub.add_argument('--tag', help='Comparison directory name for a WebUniverse batch')
    for sub in (run,vision,review):
        mode = sub.add_mutually_exclusive_group()
        mode.add_argument('--h', type=Path)
        mode.add_argument('--no-h', action='store_true')
    validate = commands.add_parser('validate-h', help='Run H preflight and a supplied interface test in the Actor image')
    validate.add_argument('--h',required=True,type=Path)
    validate.add_argument('--output',required=True,type=Path)
    validate.add_argument('--fixture',type=Path)
    validate.add_argument('--script', help='Fixture script path, relative to the fixture directory')
    commands.add_parser('sequence', help='Run Round 1, Bootstrap and Round 2 in order')
    return parser


def execute(e, options):
    action = options.action
    if action == 'config':
        print(json_text({'protocol':e.config,'batch_amendment':e.amendment,'deployment':e.site,'run_root':str(e.root)}))
        return
    number = getattr(options, 'batch', None) if action != 'evolve' else options.round
    e.snapshot(e.stage_directory(options), number)
    if action == 'prepare':
        e.prepare(options.batch)
    elif action in ('round','vision2web'):
        batch = options.batch if action=='round' else None
        e.actor(batch,e.h(batch,options.h,options.no_h))
    elif action == 'bootstrap':
        e.bootstrap(options.inputs)
    elif action == 'evolve':
        e.evolve(options.round, options.prepare_only)
    elif action == 'evaluate':
        e.evaluate(options.batch, e.judge_profile(options.profile), options.check)
    elif action == 'review':
        e.review(options.batch,options.h,not options.skip_capture,options.no_h)
    elif action == 'validate-h':
        e.validate(options.h,options.output,options.fixture,options.script)
    elif action == 'setup':
        e.setup(options.target)
    elif action == 'sequence':
        if e.h(1) is not None or e.web['h_by_batch'].get('2') != '@bootstrap' or e.web['batch_sizes'][:2] != [8,8]:
            raise ValueError('sequence requires two eight-task batches, Round 1 without H and Round 2 using @bootstrap')
        e.actor(1,None)
        e.bootstrap(None)
        e.actor(2,e.h(2))
        if e.config['review']['after_sequence']:
            for n in (1, 2):
                if e.config['review']['capture_deployment']:
                    e.review(n, evidence_only=True)
                e.review(n, e.h(n), capture=False)


def main():
    parser = cli()
    options = parser.parse_args()
    try:
        e = Experiment(options)
        if options.dry_run or options.action=='config':
            execute(e,options)
        else:
            with stage_lock(e.stage_directory(options)):
                execute(e,options)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1,f'{exc}\n')


if __name__ == '__main__':
    main()
