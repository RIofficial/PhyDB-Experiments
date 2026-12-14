#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: read-study.sh STUDY_PREFIX ORIGINAL_PHYDB_DATA ORIGINAL_SNAPSHOT_DATA}")
source_phydb=$(realpath "${2:?provide the stopped PhyDB data directory}")
source_snapshot=$(realpath "${3:?provide the stopped PostgreSQL snapshot data directory}")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
pg=$workspace/install-pg/bin
[[ $(realpath "$("$pg/pg_config" --pkglibdir)") == "$workspace/install-pg/"* ]]
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
run=$(mktemp -d "$workspace/read-study.XXXXXX")
for source in "$source_phydb" "$source_snapshot"; do
    [[ $source == "$HOME"/phydb-study.*/pg-r08-endurance-*/data && $(stat -c %u "$source") == "$(id -u)" ]]
    [[ ! -e $source/postmaster.pid && -z $(find "$source/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
done
cp -a --reflink=auto "$source_phydb" "$run/phydb"
cp -a --reflink=auto "$source_snapshot" "$run/snapshot"
mkdir "$run/left" "$run/right"
arms=(phydb snapshot)
flags=()
if [[ ${PHYDB_STUDY_RELEASE:-0} == 1 ]]; then
    release_version=${PHYDB_EVIDENCE_TEST_VERSION:-1.6}
    [[ $release_version == 1.6 || $release_version == 1.7 || $release_version == 1.8 || $release_version == 1.9 || $release_version == 1.10 || $release_version == 1.11 || $release_version == 1.12 || $release_version == 1.13 || $release_version == 1.14 || $release_version == 1.15 ]]
    cp -a --reflink=auto "$source_phydb" "$run/release"
    mkdir "$run/candidate"
    arms+=(release)
    flags+=(--release)
fi
started=()
stop_copies() {
    for data in "${started[@]}"; do "$pg/pg_ctl" -D "$data" -m fast -w stop >> "$run/stop.log" 2>&1; done
}
trap stop_copies EXIT
for arm in "${arms[@]}"; do
    case $arm in
        phydb) socket=$run/left; port=55501;;
        snapshot) socket=$run/right; port=55502;;
        release) socket=$run/candidate; port=55505;;
    esac
    "$pg/pg_ctl" -D "$run/$arm" -l "$run/$arm.log" \
        -o "-c listen_addresses='' -k '$socket' -p $port" -w start
    started+=("$run/$arm")
done
export PGHOST="$run/left" PGPORT=55501 PGDATABASE=postgres PGUSER=$(id -un)
if [[ ${PHYDB_STUDY_RELEASE:-0} == 1 ]]; then
    export PGHOST="$run/candidate" PGPORT=55505
    "$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER EXTENSION phydb_evidence UPDATE TO '$release_version'" > "$run/migration.log"
else
    "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/reads.sql" > "$run/migration.log"
    if [[ ${PHYDB_STUDY_BATCH_COSTS:-0} == 1 ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/batched-cost-tree.sql" >> "$run/migration.log"
    fi
    if [[ ${PHYDB_STUDY_MEMO:-0} == 1 ]]; then
        "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/memoized-verification.sql" >> "$run/migration.log"
    fi
fi
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/real-phy"
"$python" -u "$repo/integration/performance/read_study.py" --run "$run" \
    --source "$repo/integration-logs/server-study/soak-logs" \
    --measurements "$repo/integration-logs/real-phy/measurements.json" \
    --core "$workspace/install-core/lib/libphydb_core.so.1" --psql "$pg/psql" "${flags[@]}" 2>&1 | tee "$run/benchmark.log"
printf 'Read study result %s\n' "$run"
