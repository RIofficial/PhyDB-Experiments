#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: external-comparison.sh /path/to/build-workspace r07|spectrum|storage /path/to/input}")
phase=${2:?select r07, spectrum, or storage}
input=$(realpath "${3:?provide the phase input}")
case "$phase" in r07|spectrum|storage) ;; *) echo 'Expected r07, spectrum, or storage' >&2; exit 2 ;; esac
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster "external-$phase" 55493
"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
CREATE EXTENSION phydb;
SELECT version();
SHOW synchronous_commit;
SHOW fsync;
SHOW full_page_writes;
SHOW wal_compression;
SQL
if [[ ${PHYDB_STUDY_RELEASE:-0} == 1 ]]; then
    "$pg/psql" -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION phydb_evidence VERSION '1.6'" >> "$logs/runtime.log"
fi
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark" \
    "$python" -u "$repo/integration/external-comparison/compare.py" "$phase" "$input" \
        --data "$pgdata" --out "$logs" --core "$workspace/install-core/lib/libphydb_core.so.1" \
        2>&1 | tee "$logs/evaluation.log"
