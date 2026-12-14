#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) != 0 ]]
workspace=$(realpath "$1")
[[ $workspace == "$HOME"/phydb-study.* ]]
pg="$workspace/install-pg/bin"
out="$PWD/integration-logs/publish-spike"
data="$workspace/pg-r08-thread-115-finalbuild-final-phydb115.DtQDKS/data"
[[ -d $data && ! -e $data/postmaster.pid && $(stat -c %u "$data") == "$(id -u)" ]]
[[ -z $(find "$data/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
run=$(mktemp -d "$workspace/publish-wal-analysis.XXXXXX")
cp -a --reflink=auto "$data" "$run/data"
export PGHOST="$run" PGPORT=55539 PGDATABASE=postgres
"$pg/pg_ctl" -D "$run/data" -l "$run/server.log"     -o "-c listen_addresses='' -k '$run' -p $PGPORT -c default_transaction_read_only=on" -w start > "$out/offline-clone-start.log"
trap '"$pg/pg_ctl" -D "$run/data" -m fast -w stop > "$out/offline-clone-stop.log"' EXIT
"$pg/psql" -X -q -A -F, -P footer=off -v ON_ERROR_STOP=1 > "$out/original-nearby-xids.csv" <<'SQL'
SELECT id,version,xmin AS xid,encode(root,'hex') AS root
FROM phydb_evidence._versions WHERE version BETWEEN 219 AND 228 ORDER BY version,id;
SQL
segment=$(find "$data/pg_wal" -maxdepth 1 -type f -printf '%f\n' | awk '/^[0-9A-F]{24}$/' | sort | head -1)
if [[ -z $segment ]]; then
    segment=$(find "$data/pg_wal" -maxdepth 1 -type f -printf '%f\n' | grep -E '^[0-9A-F]{24}$' | sort | head -1)
fi
[[ $segment =~ ^[0-9A-F]{24}$ ]]
set +e
"$pg/pg_waldump" --path "$data/pg_wal" --rmgr Transaction "$segment" > "$out/original-wal-transaction.log" 2> "$out/original-waldump-end.log"
status=$?
set -e
if ((status)); then
    grep -q 'invalid record length\|end of WAL' "$out/original-waldump-end.log"
fi
[[ -s $out/original-wal-transaction.log ]]
"$pg/pg_controldata" "$data" > "$out/original-pg-control.log"
