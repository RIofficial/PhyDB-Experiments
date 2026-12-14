#!/usr/bin/env bash
set -euo pipefail
workspace=$(realpath "$1")
pg="$workspace/install-pg/bin"
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
repo=$(cd "$(dirname "$0")/../.." && pwd)
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
label=${2:-r16-final-phydb17}
[[ $label =~ ^[a-z0-9-]+$ ]]
output=$(realpath "${3:-$repo/integration-logs/r16}")
run="$workspace/soak-logs/r08-$label/run"
mapfile -t sources < <(find "$workspace" -maxdepth 2 -type d -path "*/pg-r08-$label.*/data")
[[ ${#sources[@]} == 1 && -s "$run/soak-results.json" ]]
source_data=$(realpath "${sources[0]}")
[[ ! -e "$source_data/postmaster.pid" && $(stat -c %u "$source_data") == "$(id -u)" ]]
[[ -z $(find "$source_data/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
verification=$(mktemp -d "$workspace/offline-audit.XXXXXX")
cp -a --reflink=auto "$source_data" "$verification/data"
export PGHOST="$verification" PGPORT=55508 PGUSER=$(id -un) PGDATABASE=postgres PYTHONDONTWRITEBYTECODE=1
"$pg/pg_ctl" -D "$verification/data" -l "$verification/server.log" \
    -o "-c listen_addresses='' -k '$PGHOST' -p $PGPORT -c default_transaction_read_only=on" -w start
trap '"$pg/pg_ctl" -D "$verification/data" -m fast -w stop > "$verification/stop.log" 2>&1' EXIT
"$python" - "$repo" "$workspace" "$run/soak-results.json" "$output" <<'PY'
from pathlib import Path
import json
import gzip
import sys

repo, workspace, source, output = map(Path, sys.argv[1:])
sys.path.insert(0, str(repo / 'postgresql'))
from checkpoint_audit import Snapshot, fetch_snapshot
from compare_native import native_functions
library = native_functions(workspace / 'install-core/lib/libphydb_core.so.1')
results = json.loads(source.read_bytes())
assert results['audit_status'] == 'passed' and results['clients'] == 8
offline = []
for item in results['audits']:
    rows = fetch_snapshot(str(workspace / 'install-pg/bin/psql'), item['model'])
    pin = bytes.fromhex(item['head'])
    version = Snapshot(rows).validate(library, item['model'], pin, 0, None)
    assert version == item['versions'] - 1
    path = output / (item['model'] + '.format83.jsonl.gz')
    with gzip.open(path, 'wt', encoding='utf-8') as out:
        for row in rows:
            out.write(json.dumps(row, separators=(',', ':')) + '\n')
    offline.append({'model': item['model'], 'trusted_head': item['head'],
                    'verified_versions': item['versions'], 'file': path.name})
count = sum(x['verified_versions'] for x in offline)
assert count == sum(item['versions'] for item in results['audits'])
(output/'offline-audit.json').write_text(
    json.dumps({'independent_verified_versions':count,'chains':offline},indent=2)+'\n')
print('Independent offline audit passed:',count,'versions')
PY