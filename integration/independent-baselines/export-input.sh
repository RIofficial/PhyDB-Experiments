#!/usr/bin/env bash
set -euo pipefail
out=$(realpath "$1")
[[ -d $out && -w $out && $(id -u) != 0 ]]
workspace="${PHYDB_WORKSPACE:?set PHYDB_WORKSPACE}"
source=$(realpath "${PHYDB_SOURCE_DATA:?set the offline cluster data directory}")
[[ -d $source && ! -e $source/postmaster.pid && $(stat -c %u "$source") == "$(id -u)" ]]
[[ -z $(find "$source/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
pg="$workspace/install-pg/bin"
run=$(mktemp -d "$HOME/phydb-independent-export.XXXXXX")
cp -a --reflink=auto "$source" "$run/data"
export PGHOST="$run" PGPORT=55601 PGDATABASE=postgres
"$pg/pg_ctl" -D "$run/data" -l "$out/export-server.log" -o "-c listen_addresses='' -k '$run' -p $PGPORT -c default_transaction_read_only=on" -w start
trap '"$pg/pg_ctl" -D "$run/data" -m fast -w stop' EXIT
"$pg/psql" -XqAt -v ON_ERROR_STOP=1 <<'SQL' > "$out/models.jsonl"
SELECT json_build_object('id', id, 'offsets',offsets, 'labels',labels, 'edges',edges,
                       'lo',lo, 'hi',hi, 'model_hash',encode(model_hash,'hex'),
                       'version',version, 'head',encode(root,'hex'))
FROM bench_snapshot.model ORDER BY id;
SQL
"$pg/psql" -XqAt -v ON_ERROR_STOP=1 <<'SQL' > "$out/versions.jsonl"
SELECT json_build_object('id',v.id,'version',v.version,'root',encode(v.root,'hex'),'parent',encode(v.parent,'hex'),
                         'costs',v.costs,'rl',v.rl,'rh',v.rh,'packets',
                         (SELECT json_agg(encode(p,'hex') ORDER BY ord) FROM unnest(v.packets) WITH ORDINALITY AS u(p,ord)))
FROM bench_snapshot.version v ORDER BY id,version;
SQL
[[ $(wc -l < "$out/versions.jsonl") == 3602 && $(wc -l < "$out/models.jsonl") == 2 ]]
(cd "$out" && sha256sum models.jsonl versions.jsonl > inputs.sha256)
