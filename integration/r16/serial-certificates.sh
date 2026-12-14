#!/usr/bin/env bash
set -euo pipefail
workspace=$(realpath "$1")
source_data=$(realpath "$2")
run_json=$(realpath "$3")
out=$(realpath "$4")
repo=$(cd "$(dirname "$0")/../.." && pwd)
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
[[ $source_data == "$workspace"/pg-r16-candidates.*/data && ! -e $source_data/postmaster.pid ]]
[[ -z $(find "$source_data/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
pg="$workspace/install-pg/bin"
run=$(mktemp -d "$workspace/r16-serial-export.XXXXXX")
cp -a --reflink=auto "$source_data" "$run/data"
export PGHOST="$run" PGPORT=55528 PGUSER=$(id -un) PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$repo/postgresql"
"$pg/pg_ctl" -D "$run/data" -l "$run/server.log" \
    -o "-c listen_addresses='' -k '$run' -p $PGPORT -c default_transaction_read_only=on" -w start
trap '"$pg/pg_ctl" -D "$run/data" -m fast -w stop > "$run/stop.log" 2>&1' EXIT
"${GATE5_PYTHON:-$workspace/bench-venv/bin/python}" - "$workspace" "$run_json" "$out" <<'PY'
import gzip
import json
import os
from pathlib import Path
import sys

from checkpoint_audit import Snapshot, fetch_snapshot
from compare_native import native_functions

workspace, plans, out = map(Path, sys.argv[1:])
trials = json.loads(plans.read_bytes())
reference = {m['model']: [v['root'] for v in m['versions']] for m in trials[0]['candidate']['versions']}
for trial in trials:
    assert reference == {m['model']: [v['root'] for v in m['versions']] for m in trial['candidate']['versions']}
os.environ['PGDATABASE'] = 'c_0_5'
native = native_functions(workspace/'install-core/lib/libphydb_core.so.1')
psql = str(workspace/'install-pg/bin/psql')
chains = []
for model, roots in reference.items():
    records = fetch_snapshot(psql, model)
    snapshot = Snapshot(records)
    assert all(snapshot.catalog[i][0].hex() == root for i, root in enumerate(roots))
    assert snapshot.validate(native, model, bytes.fromhex(roots[-1]), 0, None) + 1 == len(roots)
    name = f'{model}.format83.jsonl.gz'
    with gzip.open(out/name,'wt',encoding='utf-8') as dst:
        for row in records:
            dst.write(json.dumps(row, separators=(',', ':'))+'\n')
    chains.append({'model':model, 'head':roots[-1], 'versions':len(roots), 'file':name})
assert sum(r['versions'] for r in chains) == 222
(out/'synthetic-certificate-summary.json').write_text(
    json.dumps({'matching_rounds':len(trials),'verified_versions':222,'chains':chains},indent=2)+'\n',
    encoding='utf-8')
print('Independently verified 222 serial versions; identical roots in all three rounds')
PY
