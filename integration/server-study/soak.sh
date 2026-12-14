#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: soak.sh STUDY_WORKSPACE phydb12|phydb13|phydb14|phydb15|phydb16|phydb17|phydb18|phydb19|phydb110|phydb111|phydb112|phydb113|phydb114|phydb115|phydbopt|snapshot|snapcodec|snapreuse SECONDS CLIENTS capped|saturated TAG}")
arm=${2:?provide an arm}
seconds=${3:?provide duration}
clients=${4:?provide client count}
load=${5:?provide load mode}
tag=${6:?provide a unique run tag}
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
[[ $arm =~ ^(phydb1([2-9]|1[0-5])|phydbopt|snapshot|snapcodec|snapreuse)$ && $load =~ ^(capped|saturated)$ && $tag =~ ^[a-z0-9-]+$ ]]
[[ $seconds =~ ^[0-9]+$ && $clients =~ ^[0-9]+$ ]]
((seconds >= 5 && clients >= 4 && clients <= 128 && clients % 4 == 0))
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
pg=$workspace/install-pg/bin
[[ $(realpath "$("$pg/pg_config" --pkglibdir)") == "$workspace/install-pg/"* ]]
cmp "$workspace/install-core/lib/libphydb_core.so.1" "$workspace/install-pg/lib/postgresql/libphydb_core.so.1"
export PHYDB_LOG_ROOT="$workspace/soak-logs" PHYDB_CLUSTER_MAX_CONNECTIONS=$((clients+16))
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
label="r08-$tag-$arm"
[[ ! -e $PHYDB_LOG_ROOT/$label ]]
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster "$label" 55497
wal_codec="${PHYDB_WAL_COMPRESSION:-off}"
[[ $wal_codec == off || $wal_codec == pglz ]]
if [[ $wal_codec != off ]]; then
    "$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET wal_compression = '$wal_codec'" \
        > "$logs/wal-compression.log"
    "$pg/pg_ctl" -D "$pgdata" -l "$logs/server.log" -w restart >> "$logs/wal-compression.log"
fi
[[ $("$pg/psql" -XqAt -c "SHOW wal_compression") == "$wal_codec" ]]

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
SELECT version();
CREATE EXTENSION phydb VERSION '1.1';
CREATE EXTENSION phydb_evidence VERSION '1.2';
SHOW fsync;
SHOW synchronous_commit;
SHOW full_page_writes;
SHOW wal_compression;
SHOW shared_buffers;
SHOW data_checksums;
SHOW default_transaction_isolation;
SQL
if [[ $arm == snapshot || $arm == snapcodec || $arm == snapreuse ]]; then
    "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/integration/benchmark/snapshot.sql" >> "$logs/runtime.log" 2>&1
    if [[ $arm == snapcodec || $arm == snapreuse ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/packed.sql" >> "$logs/runtime.log" 2>&1
    fi
elif [[ $arm == phydbopt ]]; then
    "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/reads.sql" >> "$logs/runtime.log" 2>&1
    if [[ ${PHYDB_STUDY_BATCH_COSTS:-0} == 1 ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/batched-cost-tree.sql" >> "$logs/runtime.log" 2>&1
    fi
    if [[ ${PHYDB_STUDY_MEMO:-0} == 1 ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/memoized-verification.sql" >> "$logs/runtime.log" 2>&1
    fi
elif [[ $arm != phydb12 ]]; then
    candidate="1.${arm#phydb1}"
    "$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER EXTENSION phydb_evidence UPDATE TO '$candidate'" >> "$logs/runtime.log" 2>&1
fi

args=()
if [[ ${PHYDB_STUDY_TRACE:-0} == 1 ]]; then
    args+=(--trace)
    if [[ -n ${PHYDB_TRACE_WAL_SYNC_METHOD:-} ]]; then
        [[ $PHYDB_TRACE_WAL_SYNC_METHOD == fdatasync || $PHYDB_TRACE_WAL_SYNC_METHOD == fsync ]]
        "$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET wal_sync_method = '$PHYDB_TRACE_WAL_SYNC_METHOD'"             > "$logs/trace-wal-method.log"
        "$pg/pg_ctl" -D "$pgdata" -l "$logs/server.log" -m fast -w restart >> "$logs/trace-wal-method.log"
        [[ $("$pg/psql" -XqAt -c 'SHOW wal_sync_method') == "$PHYDB_TRACE_WAL_SYNC_METHOD" ]]
    fi
    "$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/trace-settings.log" 2>&1 <<'SQL'
ALTER SYSTEM SET track_io_timing = on;
ALTER SYSTEM SET track_wal_io_timing = on;
ALTER SYSTEM SET log_lock_waits = on;
ALTER SYSTEM SET log_checkpoints = on;
ALTER SYSTEM SET log_min_duration_statement = 250;
ALTER SYSTEM SET log_parameter_max_length = 0;
SELECT pg_reload_conf();
SQL
fi
"$python" -u "$repo/integration/r08/soak_matrix.py" --data "$pgdata" --out "$logs/run" \
    --measurements "$repo/integration-logs/real-phy/measurements.json" --arm "$arm" \
    --seconds "$seconds" --clients "$clients" --load "$load" "${args[@]}" 2>&1 | tee "$logs/soak.log"
