# Bootstrap experiment inputs

Read `index.json` for the eight tasks in recorded run order. Each task directory contains the original task instruction and the prompt actually sent to the Actor. The generated workspace retains the provided reference screenshots and resources alongside the generated source and other outputs.

The original Actor stream and native Claude Code JSONL are both included for each attempt. The index also locates the receipt, temporary artifacts and file history. `round1-run-record.json` contains the original summary record. Its host paths are historical. Use `index.json` to find the files in this container.

When review evidence is available, the task's `verification` index entry points to `experience/<id>/verification/`. Start with `review-summary.json` for the deployment mode (`start.sh` or static fallback), outcome and available views. If deployment fails before the browser starts, the summary and logs can be the only evidence. Successful captures include the rendered desktop, tablet and mobile PNGs. New captures report document size, horizontal overflow in pixels, broken image count and sources (up to ten), visible text length and diagnostic counts per viewport. `capture.json` contains the individual browser diagnostics. The `activity` entry points to `experience/<id>/activity.json` for per-attempt tool counts, capability calls, errors and repeated commands. Evolution uses these same relative paths under `new_experience/` and `memory/round-NN/`.

The Capability Contract Schema is `contract.schema.json`.

## Validate H0 in the Actor image

Work in `/work`. Write the capability library to `H0/` and the report to `bootstrap_report.md`. Keep fixtures elsewhere, such as `validation/fixtures/`.

Run `bootstrap-validate` for dependency preparation only. To run execution checks in the same prepared Actor container, write a shell file under your fixture directory and invoke the helper with paths relative to `/work` and that fixture.

```bash
bootstrap-validate --fixture validation/fixtures --script check.sh
```

Each invocation creates a fresh container using the Actor image. Your fixture directory becomes its `/workspace`. H0 is mounted read-only as `/workspace/CLAUDE.md` and `/workspace/.claude/skills/`. The existing dependency preflight reads the contracts and uses the default container Python, with a 180-second limit. The check file runs only after successful preflight, from `/workspace`, using the same default Python. It can invoke the generated Capability entry points and localhost fixture services. The helper preserves logs, return codes and fixture outputs under the printed `/validation/<id>/` path. Use those records in the bootstrap report.

Write fixture assertions for the documented outputs. Use the fixture's PATH commands `python` or `python3` with the default interpreter startup. These record H scripts executed as `__main__` and H modules whose named Python functions complete during that invocation. A bare import leaves an imported helper untested. For subprocesses, invoke `python` or `python3` through PATH as well. Absolute interpreter paths, other interpreter names, and flags that disable the startup hook (such as `-I`, `-E`, and `-S`) bypass automatic observation. For shell, Node, or other executable programs, invoke `validate-script` with the path relative to the mounted skills directory. It forwards arguments, stdin, stdout, and the program's exit status. For example:

```bash
set -eu
python3 .claude/skills/inspect/scripts/measure.py sample.png > measurement.json
validate-script summarize/scripts/report.sh measurement.json > report.txt
test -s report.txt
```

Each fixture result lists `executed_scripts` and `untested_scripts`. The runner combines successful fixtures against the final H0 snapshot and records their result paths under each script in `artifacts.script_coverage`. The remaining paths appear in `artifacts.untested_scripts`. A failed child invocation or fixture contributes no successful coverage for that invocation. All declared file entry points and generated scripts must have a successful invocation before Round 2. If you change H0, repeat the necessary fixtures on the final revision. Use explicit calls for imported helpers, and use a shebang and executable bit for programs requiring an interpreter other than Python, Bash, or Node.

## Harness Hooks (Optional)

`H/settings.json` mounts read-only at `/root/.claude/settings.json` and `H/hooks/` at `/workspace/.claude/hooks/` when present. See `hooks.schema.json`. The `hooks` object is the only top-level key. It accepts `PreToolUse`, `PostToolUse`, `Stop` and `UserPromptSubmit`. Each event contains matcher entries with an optional string `matcher` and a nonempty list of command hooks. Use a literal script path under `/workspace/.claude/hooks/` or `/workspace/.claude/skills/<cap>/`. Every command hook must specify an integer `timeout` from 1 to 60 seconds, inclusive.

```json
{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"python3 /workspace/.claude/hooks/check.py","timeout":5}]}]}}
```

Claude Code 2.1.221 passes a JSON object on stdin. The tested events included `hook_event_name`, `session_id`, `transcript_path`, `cwd` and `permission_mode`. Both tool events included `tool_name`, `tool_input` and `tool_use_id`. These responses were observed with the real CLI and a local model fixture.

| Event | Hook output and exit status | Next model request |
| --- | --- | --- |
| PreToolUse | Exit 0, empty stderr, stdout `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"reason"}}` | The denied tool did not run. Its `tool_result` contained the reason and `is_error: true`. Exit 0 with empty streams allowed the next tool call. |
| PostToolUse | Read the result from `tool_response`. Exit 0, empty stderr, stdout `{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"feedback"}}`. | The successful tool result and a separate system-reminder text containing the feedback arrived together. |
| Stop | On `stop_hook_active: false`, write the feedback to stderr, leave stdout empty and exit 2. On the next Stop, `stop_hook_active` was true. | The first Stop delivered the feedback to the model. Exit 0 with empty streams on the second Stop let the session finish. |

To record coverage, pipe representative stdin JSON to `python3 /workspace/.claude/hooks/check.py` or `validate-script hooks/check.sh` in a validation fixture. Assert the output and exit status for the event you exercise. Every inventoried `hooks/<path>` needs a successful invocation on the final H. For a Stop hook that exits 2 to block, exercise the exit-0 release path as well.

## Actor Task Clock

The Actor Runner writes `/workspace/.runtime/task_clock.json` when the Actor starts. It contains `start_timestamp`, `deadline_timestamp`, and `time_budget_seconds`. Timestamps are Unix timestamps in seconds. The fixed user-level Claude Code instructions document this interface. It is available independently of H.

An execution fixture receives the same interface. After preflight, the validator writes a fresh clock immediately before starting the fixture. Its deadline is the timeout enforced for that fixture. Dependency-only validation does not start an execution clock.
