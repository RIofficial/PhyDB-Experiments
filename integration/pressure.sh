#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: pressure.sh /path/to/build-workspace /path/to/measurements.json [seconds]}")
measurements=$(realpath "${2:?provide the validated measurements.json from real-phy/prepare.py}")
seconds=${3:-300}
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
"$python" -c 'import numpy, ortools, psycopg'
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster pressure 55492

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
SELECT version();
SHOW synchronous_commit;
SHOW fsync;
SHOW full_page_writes;
SHOW shared_buffers;
SHOW work_mem;
CREATE EXTENSION phydb;
CREATE EXTENSION phydb_evidence;
SELECT extname,extversion FROM pg_extension WHERE extname IN ('phydb','phydb_evidence') ORDER BY extname;
SQL

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/real-phy" \
    "$python" -u "$repo/integration/benchmark/pressure.py" --data "$pgdata" --measurements "$measurements" \
        --out "$logs" --seconds "$seconds" 2>&1 | tee "$logs/pressure.log"
