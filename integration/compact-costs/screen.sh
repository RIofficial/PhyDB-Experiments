#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
shift
[[ -d $workspace && $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_LOG_ROOT=$(mktemp -d "$workspace/compact-screen.XXXXXX")
export PHYDB_EVIDENCE_PREBUILT=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster r16-candidates 55531
printf 'Compact costs screen %s\n' "$logs"
"$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET autovacuum=off" -c 'SELECT pg_reload_conf()' > "$logs/settings.log"
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance:$repo/integration/r16"
GATE5_PYTHON=${GATE5_PYTHON:-python3}
"$GATE5_PYTHON" -u "$repo/integration/compact-costs/screen.py" --data "$pgdata" --repo "$repo" --out "$logs" "$@" |& tee "$logs/benchmark.log"
