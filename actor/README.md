# Vision2Web Actor runtime

The main experiment CLI prepares a batch with one task list, one portable JSON configuration, and an absolute site environment file. The low-level commands below accept the same files. Select a distinct writable output directory for each run.

```bash
here=actor/local_qwen38/portable_l1
bash "$here/submit.sh" /absolute/site.env --dry-run --wait
bash "$here/submit.sh" /absolute/site.env --wait
bash "$here/preflight.sh" /absolute/site.env TASK --output /absolute/fresh-preflight
bash "$here/evaluate.sh" /absolute/site.env --input /absolute/l1-results --check
bash "$here/evaluate.sh" /absolute/site.env --input /absolute/l1-results --output /absolute/l1-evaluation --run
```

Set `V2W_ROOT` to the absolute `actor/` directory. `V2W_DATASETS_DIR/webpage/<task>` holds three JPEG prototypes, optional resources and the L1 workflow. Select the ordered tasks with `V2W_TASK_LIST` and the run directory with `V2W_OUTPUT`. Set `V2W_DATASET_KIND` to `vision2web` or `webuniverse`. The actor uses the original Vision2Web webpage prompt for both sources.

Set `V2W_CONFIG` to the batch JSON. It controls the model, Actor parameters, GPU count, serving parameters, concurrency and timeouts. `config.json` beside the launchers gives the preliminary 4-GPU, two-Actor-per-replica profile. Assignments repeat in waves. Each task gets its own workspace, attempt directory and session.

Provide `V2W_PYTHON`, `V2W_VLLM_PYTHON`, `V2W_MODEL_DIR`, `V2W_SANDBOX_IMAGE`, `V2W_CONTAINER_ENGINE`, `V2W_CONTAINER_BIN` and a local vLLM token file at `V2W_API_KEY_FILE`. An optional `V2W_IMAGE_ARCHIVE` supplies images on compute nodes. A fresh installation can use `setup.sh /absolute/site.env benchmark|vllm|image|data|model`. Use the original prebuilt runtime to reproduce the original execution environment. Configure Slurm partition/account/memory/CPUs for the site.

A nonempty `V2W_H0_DIR` points to an H library with `orchestrator.md` and `capabilities/`. Without H, omit the variable or set it empty. The same worker mounts the workspace, installs declared packages plus Pillow and NumPy using its default Python and checks required commands. The 180-second limit applies before the Actor starts. `V2W_H_PIP_CACHE` can point to a shared pip download cache. The wrapper supplies fixed user-level runtime instructions. The Actor launch creates `/workspace/.runtime/task_clock.json` with its actual timeout; retried attempts receive the remaining task budget.

The Slurm batch script writes the submitted argv and job ID under `_control/`. `--wait` blocks on completion. Set `V2W_RECORD_NETWORK=1` for WebUniverse batches on Podman to launch the repository network recorder. Review observes each attempt's trace, Actor stream, tool returns, preflight log, temporary files and final workspace under the run output. Unresolved service or task exceptions keep the allocation held. After fixing the cause on the allocated node, create `_control/retry-server-<replica>` or `_control/retry-<task>` for individual failures. If the entire batch step has returned, follow its log and create `_control/retry-supervisor` to resume. A completed Actor without a start script counts as a completed attempt with failed delivery. The batch exits successfully after terminal attempts and artifact reporting complete.

The CPU preflight entry uses the real container and the ordinary workspace copy and dependency routines. To validate Task Clock end to end, use the benchmark Python to run `tests/test_task_clock_cpu.py --output /absolute/fresh-output [--h /absolute/H]` under the site's Podman image, storage and cache settings. This test drives a real Claude CLI with a local scripted SSE fixture. Its intentional timeout exercises tool access and container cleanup. [Benchmark protocol and source information](SOURCES.md)
