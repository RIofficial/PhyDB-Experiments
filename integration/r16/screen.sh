#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
shift
[[ -d $workspace && $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_LOG_ROOT=$(mktemp -d "$workspace/r16-screen.XXXXXX")
export PHYDB_EVIDENCE_PREBUILT=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
printf 'R16 screening log root %s\n' "$PHYDB_LOG_ROOT"
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster r16-candidates 55510
"$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET autovacuum = off" \
    -c "SELECT pg_reload_conf()" > "$logs/settings.log"
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance"
"${GATE5_PYTHON:-$workspace/bench-venv/bin/python}" -u "$repo/integration/r16/screen.py" \
  --data "$pgdata" --repo "$repo" --out "$logs" "$@" |& tee "$logs/benchmark.log"