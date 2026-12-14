#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: real-phy.sh /path/to/build-workspace /path/to/measurements.json}")
measurements=$(realpath "${2:?provide the validated measurements.json from real-phy/prepare.py}")
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
"$python" -c 'import numpy, ortools, psycopg'
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster real-phy 55491

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
SELECT version();
SHOW synchronous_commit;
SHOW fsync;
CREATE EXTENSION phydb;
CREATE EXTENSION phydb_evidence;
SELECT extname,extversion FROM pg_extension WHERE extname IN ('phydb','phydb_evidence') ORDER BY extname;
SQL

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark" \
    "$python" -u "$repo/integration/real-phy/evaluate.py" --data "$pgdata" --measurements "$measurements" \
        --out "$logs" --psql "$pg/psql" --core "$workspace/install-core/lib/libphydb_core.so.1" \
        2>&1 | tee "$logs/evaluation.log"
