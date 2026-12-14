#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath -m "${1:?usage: r08.sh WORKSPACE NEW_OUTPUT gates|diagnostic|scale|stress|cross-task [args]}")
out=$(realpath -m "${2:?specify a NEW output directory}")
profile=${3:?specify gates|diagnostic|scale|stress|cross-task}; shift 3
[[ ! -e $out ]] || { echo 'Output already exists; select a new directory.' >&2; exit 1; }
mkdir -p "$out"
exec > >(tee "$out/driver.log") 2>&1
pg=$workspace/install-pg/bin; python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
export PHYDB_LOG_ROOT=$out/logs PYTHONDONTWRITEBYTECODE=1
# All live scripts install extensions into the supplied build prefix. Never point at production.
[[ ${PHYDB_R08_ALLOW_INSTALL:-0} == 1 && $(id -u) != 0 ]] || { echo 'Use an inactive dedicated non-root Gate-0/1 build workspace; explicitly set PHYDB_R08_ALLOW_INSTALL=1.'; exit 2; }
for name in postgres pg_config initdb pg_ctl psql; do test -x "$pg/$name" || { echo "Missing $pg/$name; Gate 0 not ready"; exit 2; }; done
"$pg/postgres" --version; [[ $("$pg/postgres" --version) == *'18.7' ]] || { echo 'Expected PostgreSQL 18.7 for controlled comparison'; exit 2; }
test -f "$("$pg/pg_config" --pgxs)"; test -f "$("$pg/pg_config" --includedir-server)/postgres.h"
module=$("$pg/pg_config" --pkglibdir); [[ $(realpath "$module") == "$workspace/install-pg/"* ]] || { echo 'Unexpected installation prefix'; exit 2; }
# Original Gate-1 core must be restored, especially after R05 diagnostic installs.
cmp "$module/libphydb_core.so.1" "$workspace/install-core/lib/libphydb_core.so.1"
"$python" -c 'import psycopg, cryptography, numpy, ortools'
(cd "$repo"; sha256sum -c SHA256SUMS) > "$out/frozen-sha256.log"
if git -C "$repo" rev-parse HEAD > "$out/git-head.txt" 2>/dev/null; then :; fi
measurements=$repo/integration-logs/real-phy/measurements.json
mark() { printf '%s\t%s\n' "$(date -u +%FT%TZ)" "$*" >> "$out/status.tsv"; }
mark "START $profile"
trap 'rc=$?; mark "EXIT $profile code=$rc"' EXIT
stress() (
    local arm=$1 seconds=$2 clients=$3 load=$4 rep=$5 trace=${6:-0} gate
    [[ $arm =~ ^(phydb12|phydb15|snapshot)$ && $seconds =~ ^[0-9]+$ && $clients =~ ^[0-9]+$ && $load =~ ^(capped|saturated)$ ]] || exit 2
    (( seconds >= 5 && seconds <= 86400 && clients >= 4 && clients <= 128 && clients % 4 == 0 )) || exit 2
    gate="r08-$arm-$clients-$seconds-$load-$rep"
    export PHYDB_CLUSTER_MAX_CONNECTIONS=$((clients+16))
    source "$repo/integration/evidence-test-cluster.sh"
    start_evidence_cluster "$gate" 55497
    "$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
CREATE EXTENSION phydb VERSION '1.1';
CREATE EXTENSION phydb_evidence VERSION '1.2';
SHOW fsync;
SHOW synchronous_commit;
SHOW full_page_writes;
SQL
    if [[ $arm == phydb15 ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER EXTENSION phydb_evidence UPDATE TO '1.5'" >> "$logs/runtime.log" 2>&1
    elif [[ $arm == snapshot ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/integration/benchmark/snapshot.sql" >> "$logs/runtime.log" 2>&1
    fi
    args=()
    if [[ $trace == 1 ]]; then
        args+=(--trace)
        "$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/trace-settings.log" 2>&1 <<'SQL'
ALTER SYSTEM SET track_io_timing = on;
ALTER SYSTEM SET track_wal_io_timing = on;
ALTER SYSTEM SET track_functions = 'all';
ALTER SYSTEM SET log_lock_waits = on;
ALTER SYSTEM SET log_checkpoints = on;
ALTER SYSTEM SET log_autovacuum_min_duration = 0;
ALTER SYSTEM SET log_min_duration_statement = 250;
ALTER SYSTEM SET log_parameter_max_length = 0;
SELECT pg_reload_conf();
SQL
    fi
    "$python" -u "$repo/integration/r08/soak_matrix.py" --data "$pgdata" --measurements "$measurements" --out "$logs/run" --arm "$arm" --seconds "$seconds" --clients "$clients" --load "$load" "${args[@]}" 2>&1 | tee "$logs/soak.log"
    if [[ $trace == 1 ]]; then
        "$python" "$repo/integration/r01/analyze_trace.py" "$logs/run" --threshold-ms 250 > "$logs/slow-call-associations.json"
    fi
    mark "PASS $gate"
)
case "$profile" in
 gates)
    repeats=${1:-3}; [[ $repeats =~ ^[1-9]$|^10$ ]] || exit 2
    for codec in off pglz; do
        bash "$repo/integration/r03.sh" "$workspace" "$repeats" "$codec"; mark "PASS r03-$codec"
        bash "$repo/integration/r04.sh" "$workspace" "$repeats" "$codec"; mark "PASS r04-$codec"
    done
    for mode in 0 1 2; do
        PHYDB_R06_ALLOW_INSTALL=1 bash "$repo/integration/r06.sh" "$workspace" "$mode" "$repeats"; mark "PASS r06-$mode"
        cmp "$module/libphydb_core.so.1" "$workspace/install-core/lib/libphydb_core.so.1"
    done
    ;;
 diagnostic) stress phydb12 300 8 capped 1 1;;
 scale)
    seconds=${1:-60}; repeats=${2:-3}; [[ $repeats =~ ^[1-9]$|^10$ ]] || exit 2
    for ((rep=1;rep<=repeats;rep++)); do
      for clients in 4 8 16 32 64 128; do
        for load in capped saturated; do
          if (( rep % 2 )); then arms=(phydb12 snapshot); else arms=(snapshot phydb12); fi
          for arm in "${arms[@]}"; do stress "$arm" "$seconds" "$clients" "$load" "$rep"; done
        done
      done
    done;;
 stress)
    arm=${1:-phydb12}; seconds=${2:-300}; clients=${3:-8}; load=${4:-capped}
    # Candidate is opt-in, not default; it must pass R03/R04 gates before use.
    if [[ $arm == phydb15 && ${PHYDB_R08_CANDIDATE_ACK:-0} != 1 ]]; then echo 'Verify R03/R04 live gates before explicitly opting into 1.5.'; exit 2; fi
    stress "$arm" "$seconds" "$clients" "$load" 1;;
 cross-task)
    (
    source "$repo/integration/evidence-test-cluster.sh"
    start_evidence_cluster r08-cross-task 55497
    # start_evidence_cluster replaces EXIT trap; use a subshell to keep status logging in parent.
    "$pg/psql" -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION phydb VERSION '1.1'" > "$logs/runtime.log"
    "$python" "$repo/integration/r08/sql_cross_task.py" --data "$pgdata" --out "$logs/results.json"
    )
    mark 'PASS cross-task';;
 *) echo 'Invalid profile'; exit 2;;
esac
mark "COMPLETE $profile"
