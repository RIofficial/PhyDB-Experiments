#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
source_data=$(realpath "$2")
pins=$(realpath "$3")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
[[ $source_data == "$HOME"/phydb-study.*/pg-r08-endurance-*/data ]]
[[ ! -e $source_data/postmaster.pid && -z $(find "$source_data/pg_tblspc" -mindepth 1 -maxdepth 1 -print -quit) ]]
pg="$workspace/install-pg/bin"
run=$(mktemp -d "$workspace/r16-audit-pair.XXXXXX")
started=()
stop_candidates() {
    for data in "${started[@]}"; do
        "$pg/pg_ctl" -D "$data" -m fast -w stop >> "$run/stop.log" 2>&1
    done
}
trap stop_candidates EXIT
for version in 6 7; do
    cp -a --reflink=auto "$source_data" "$run/data$version"
    "$pg/pg_ctl" -D "$run/data$version" -l "$run/server-$version.log" \
        -o "-c listen_addresses='' -k '$run' -p 5552$version" -w start
    started+=("$run/data$version")
    PGHOST="$run" PGPORT="5552$version" "$pg/psql" -X -d postgres -v ON_ERROR_STOP=1 \
        -c "ALTER EXTENSION phydb_evidence UPDATE TO '1.$version'"
done
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark"
"${GATE5_PYTHON:-$workspace/bench-venv/bin/python}" - "$run" "$pins" <<'PY'
import json
from pathlib import Path
import sys
from statistics import median

import psycopg
from run import measure, write_json

root, file = map(Path, sys.argv[1:])
pins = json.loads(file.read_bytes())
assert pins['audit_status']=='passed' and len(pins['audits'])==2
rows = []
for repeat in range(6):
    for version in ((6,7) if repeat%2==0 else (7,6)):
        with psycopg.connect(host=str(root),port=55520+version,dbname='postgres',autocommit=True,
                             prepare_threshold=0,options='-c jit=off -c statement_timeout=120000') as conn:
            assert conn.execute("SELECT extversion FROM pg_extension WHERE extname='phydb_evidence'").fetchone()[0]==f'1.{version}'
            total_ms = 0
            count = 0
            for pin in pins['audits']:
                ms, n = measure(lambda: conn.execute('SELECT phydb_evidence.audit(%s,%s,0)',
                                    (pin['model'],bytes.fromhex(pin['head']))).fetchone()[0])
                assert n == pin['versions']
                total_ms += ms
                count += n
            assert count == 3602
            rows.append({'repeat':repeat,'version':f'1.{version}', 'ms':total_ms,'versions':count})
summary = {v:median(r['ms'] for r in rows if r['version']==v) for v in ('1.6','1.7')}
write_json(root/'audit-pair.json', {'p50_ms':summary,'rounds':rows})
print(summary)
PY
printf 'R16 audit pair %s\n' "$run"