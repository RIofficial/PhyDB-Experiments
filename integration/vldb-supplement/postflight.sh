#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
out="${PHYDB_RESULTS:-$HOME/phydb-results}/VLDB-supplement/$1"
workspace="${PHYDB_WORKSPACE:?set PHYDB_WORKSPACE}"
pg="$workspace/install-pg/bin"
grep -q 'server stopped' "$out/scale/stop.log"
data=$(sed -n 's/^data_directory=//p' "$out/provenance.log")
[[ $data == "$workspace"/pg-scale.*/data && -d $data && ! -e $data/postmaster.pid ]]
sock=$(mktemp -d "$workspace/vldb-postflight.XXXXXX")
log="$out/postflight"
mkdir "$log"
sha256sum -c "$workspace/release-binaries.sha256" > "$log/binaries.log"
"$pg/pg_ctl" -D "$data" -l "$log/server.log" -o "-c listen_addresses='' -c default_transaction_read_only=on -k '$sock' -p 55608" -w start
trap '"$pg/pg_ctl" -D "$data" -m fast -w stop > "$log/stop.log"' EXIT
export PGHOST="$sock" PGPORT=55608
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark"
"${GATE5_PYTHON:-python3}" - "$out" <<'PY'
import json
from pathlib import Path
import sys
import psycopg
from run import audit_one, connect, measure, write_json

out=Path(sys.argv[1])
measurements=json.loads((out/"scale-results.json").read_bytes())
proofs={}
for case in ("repeat","shape"):
    pin=measurements[case][-1]
    fixture=json.loads((out/f"fixture-{case}.json").read_bytes())
    with connect(f"scale_{case}") as db:
        if db.execute("SHOW transaction_read_only").fetchone()[0]!="on":
            raise RuntimeError("postflight must be read-only")
        root=bytes.fromhex(pin["head"])
        ms,found=measure(lambda:audit_one(db,"phydb_zlib",fixture["model"],root))
        if found!=100000 or found!=pin["versions"]:
            raise RuntimeError("persisted chain count differs after restart")
        try:
            audit_one(db,"phydb_zlib",fixture["model"],b"\x00"+root[1:] if root[0] else b"\x01"+root[1:])
        except psycopg.Error as error:
            if error.sqlstate!="22023":
                raise
        else:
            raise RuntimeError("invalid trusted root was accepted")
        proofs[case]={"versions":found,"root":root.hex(),"audit_ms":ms,"wrong_root_rejected":True}
write_json(out/"postflight/audit-after-restart.json",proofs)
print(proofs)
PY
