# Bootstrap experiment inputs

Read `index.json` for the eight tasks in recorded run order. Each task directory contains the original task instruction and the prompt actually sent to the Actor. The generated workspace retains the provided reference screenshots and resources alongside the generated source and other outputs.

The original Actor stream and native Claude Code JSONL are both included for each attempt. The index also locates the receipt, temporary artifacts and file history. `round1-run-record.json` contains the original summary record. Its host paths are historical. Use `index.json` to find the files in this container.

The Capability Contract Schema is `contract.schema.json`.

## Validate H0 in the Actor image

Work in `/work`. Write the capability library to `H0/` and the report to `bootstrap_report.md`. Keep fixtures elsewhere, such as `validation/fixtures/`.

Run `bootstrap-validate` for dependency preparation only. To run execution checks in the same prepared Actor container, write a shell file under your fixture directory and invoke the helper with paths relative to `/work` and that fixture.

```bash
bootstrap-validate --fixture validation/fixtures --script check.sh
```

Each invocation creates a fresh container using the Actor image. Your fixture directory becomes its `/workspace`. H0 is mounted read-only as `/workspace/CLAUDE.md` and `/workspace/.claude/skills/`. The existing dependency preflight reads the contracts and uses the default container Python, with a 180-second limit. The check file runs only after successful preflight, from `/workspace`, using the same default Python. It can invoke the generated Capability entry points and localhost fixture services. The helper preserves logs, return codes and fixture outputs under the printed `/validation/<id>/` path. Use those records in the bootstrap report.

The runner retains the H0 snapshot used by each validation. If you change H0 afterward, rerun validation on the final files before delivery.

## Actor Task Clock

The Actor Runner writes `/workspace/.runtime/task_clock.json` when the Actor starts. It contains `start_timestamp`, `deadline_timestamp`, and `time_budget_seconds`. Timestamps are Unix timestamps in seconds. The fixed user-level Claude Code instructions document this interface. It is available independently of H.
