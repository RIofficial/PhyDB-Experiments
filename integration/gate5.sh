#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: gate5.sh /path/to/build-workspace}")
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
"$python" -c 'import cryptography, numpy, ortools, psycopg'
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster gate5 55489

{
    date --iso-8601=seconds
    uname -srmo
    lscpu
    sed -n '/^MemTotal:/p' /proc/meminfo
    df -T "$pgdata"
    "$pg/pg_config"
} > "$logs/host-environment.log"

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
SELECT version();
SHOW synchronous_commit;
SHOW fsync;
SHOW full_page_writes;
SHOW shared_buffers;
SHOW wal_compression;
SHOW work_mem;
SHOW default_transaction_isolation;
CREATE DATABASE bench_raw;
CREATE DATABASE bench_zlib;
CREATE DATABASE bench_snapshot;
SQL
for db in postgres bench_raw bench_zlib bench_snapshot; do
    "$pg/psql" -X -d "$db" -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION phydb; CREATE EXTENSION phydb_evidence;' \
        >> "$logs/runtime.log" 2>&1
done
for db in postgres bench_snapshot; do
    "$pg/psql" -X -d "$db" -v ON_ERROR_STOP=1 -f "$repo/integration/benchmark/snapshot.sql" \
        >> "$logs/runtime.log" 2>&1
done

export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$repo/postgresql"
for phase in solvers history recovery; do
    "$python" -u "$repo/integration/benchmark/run.py" --phase "$phase" \
        --core "$workspace/install-core/lib/libphydb_core.so.1" --out "$logs" --data "$pgdata" \
        --psql "$pg/psql" --pg-ctl "$pg/pg_ctl" --server-log "$logs/server.log" 2>&1 | tee "$logs/$phase.log"
done
"$python" "$repo/integration/benchmark/report.py" "$logs" > "$logs/report-validation.log" 2>&1
