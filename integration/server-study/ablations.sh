#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: ablations.sh STUDY_WORKSPACE}")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
pg=$workspace/install-pg/bin
[[ $(realpath "$("$pg/pg_config" --pkglibdir)") == "$workspace/install-pg/"* ]]
cmp "$workspace/install-core/lib/libphydb_core.so.1" "$workspace/install-pg/lib/postgresql/libphydb_core.so.1"
[[ ! -e $workspace/logs/ablations ]]
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster ablations 55496
"$pg/psql" -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION phydb; CREATE EXTENSION phydb_evidence;' > "$logs/runtime.log" 2>&1
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark" \
    "$python" -u "$repo/integration/server-study/ablations.py" --data "$pgdata" \
        --gate5 "$repo/integration-logs/gate5" --out "$logs" --psql "$pg/psql" \
        --core "$workspace/install-core/lib/libphydb_core.so.1" 2>&1 | tee "$logs/ablation.log"
