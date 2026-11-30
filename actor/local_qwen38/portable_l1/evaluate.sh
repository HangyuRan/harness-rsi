#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/_env.sh" "${1:?Pass an absolute site.env path}"
shift
if [[ -n "${V2W_JUDGE_ENV:-}" && -f "$V2W_JUDGE_ENV" ]]; then
  set -a; source "$V2W_JUDGE_ENV"; set +a
fi
unset V2W_BIND_WORKSPACE V2W_BIND_TRACE V2W_STREAM_LOG_DIR V2W_REASONING_EFFORT
export V2W_CONTAINER_SUFFIX="eval-$$"
cd "$V2W_ROOT"
exec "$V2W_PYTHON" -u "$HERE/evaluate.py" "$@"
