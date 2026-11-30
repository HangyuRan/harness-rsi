#!/usr/bin/env bash
# Slurm copies this script to a spool. The submission passes the installed paths.
site="$1"
here="$2"
output="$3"
control="$output/_control"
mkdir -p "$control"
run_attempt() (
  set -euo pipefail
  source "$here/_env.sh" "$site"
  repo="$(dirname "$V2W_ROOT")"
  export PYTHONPATH="$repo:$PYTHONPATH"
  job_tmp="${V2W_JOB_PODMAN_DIR:-${SLURM_TMPDIR:-/tmp}/harness-rsi-${UID}-${SLURM_JOB_ID}}"
  export V2W_PODMAN_ROOT="$job_tmp/storage" V2W_PODMAN_RUNROOT="$job_tmp/run"
  model="$("$V2W_PYTHON" -c 'import json, sys; print(json.load(open(sys.argv[1]))["model"])' "$V2W_CONFIG")"
  watcher=''
  if [[ "${V2W_RECORD_NETWORK:-0}" == 1 && "${V2W_DATASET_KIND:-}" == webuniverse && "$V2W_CONTAINER_ENGINE" == podman ]]; then
    ready="$control/network-ready-$SLURM_JOB_ID-$BASHPID"
    "$V2W_PYTHON" -u -m review.watch_network --results "$output" --model "$model" \
      --podman-dir "$job_tmp" --podman "$V2W_CONTAINER_BIN" --ready-file "$ready" >> "$control/network-monitor.log" 2>&1 &
    watcher=$!
    while [[ ! -f "$ready" ]]; do
      if ! kill -0 "$watcher" 2>/dev/null; then
        echo "Network recorder exited before initialization. See $control/network-monitor.log" >&2
        return 1
      fi
      sleep 1
    done
  fi
  result=0
  bash "$here/launch.sh" "$site" || result=$?
  if [[ -n "$watcher" ]]; then
    # Flush captures before the batch writes its report.
    kill -TERM "$watcher" 2>/dev/null || true
    wait "$watcher" || result=1
  fi
  ((result == 0)) || return "$result"
  "$V2W_PYTHON" -m review.report --results "$output" --model "$model" --output "$output/report.json"
)
while :; do
  # The subshell can use errexit while the batch remains available for repair.
  run_attempt
  status=$?
  if ((status == 0)); then exit 0; fi
  printf 'Batch step exited %s. Allocation held. Repair on this node and touch %s/retry-supervisor to resume.\n' "$status" "$control" >&2
  until [[ -f "$control/retry-supervisor" ]]; do sleep 10; done
  rm -f "$control/retry-supervisor"
done
