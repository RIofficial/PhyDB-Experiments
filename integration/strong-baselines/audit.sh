#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
out=$(realpath "$2")
src_phydb=$(realpath "$3")
src_snapshot=$(realpath "$4")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
for data in "$src_phydb" "$src_snapshot"; do
    [[ $data == "$HOME"/phydb-study.*/pg-r08-endurance-*/data && ! -e $data/postmaster.pid ]]
    [[ $(stat -c %u "$data") == "$(id -u)" && -z $(find "$data/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
done
pg="$workspace/install-pg/bin"
sha256sum -c "$workspace/release-binaries.sha256" > "$out/audit-binaries.log"
run=$(mktemp -d "$workspace/strong-audit.XXXXXX")
started=()
stop() {
    for data in "${started[@]}"; do
        "$pg/pg_ctl" -D "$data" -m fast -w stop >> "$out/audit-stop.log"
    done
}
trap stop EXIT
cp -a --reflink=auto "$src_phydb" "$run/phydb"
cp -a --reflink=auto "$src_snapshot" "$run/snapshot"
export PGHOST="$run" PGDATABASE=postgres PGUSER=$(id -un) TZ=UTC
"$pg/pg_ctl" -D "$run/phydb" -l "$out/audit-server-phydb.log" -o "-c listen_addresses='' -k '$run' -p 55541" -w start
started+=("$run/phydb")
"$pg/pg_ctl" -D "$run/snapshot" -l "$out/audit-server-snapshot.log" -o "-c listen_addresses='' -k '$run' -p 55542" -w start
started+=("$run/snapshot")
PGPORT=55541 "$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER EXTENSION phydb_evidence UPDATE TO '1.15'" > "$out/audit-migration.log"
PGPORT=55542 "$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/packed.sql"     -f "$repo/integration/strong-baselines/snapshot-audit.sql" > "$out/audit-setup.log"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance:$repo/integration/real-phy"
python=${GATE5_PYTHON:-python3}
"$python" -u "$repo/integration/strong-baselines/audit.py" "$repo" "$out" "$run" |& tee "$out/audit.log"
