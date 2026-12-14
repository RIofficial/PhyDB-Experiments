#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: packed-study.sh STUDY_PREFIX}")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
pg=$workspace/install-pg/bin
[[ $(realpath "$("$pg/pg_config" --pkglibdir)") == "$workspace/install-pg/"* ]]
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
export PHYDB_LOG_ROOT=$(mktemp -d "$workspace/packed-logs.XXXXXX")
printf 'Packed study log root %s\n' "$PHYDB_LOG_ROOT"
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster r09 55503
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark" \
    "$python" -u "$repo/integration/performance/packed_study.py" --data "$pgdata" --repo "$repo" \
    --out "$logs" --comparison "${2:-all}" 2>&1 | tee "$logs/benchmark.log"
