#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: r04.sh /path/to/build-workspace [repeats] [off|pglz]}")
repeats=${2:-3}
compression=${3:-off}
[[ $compression == off || $compression == pglz ]] || { echo 'Expected off or pglz' >&2; exit 1; }
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
pg=$workspace/install-pg/bin
for name in postgres initdb pg_ctl psql pg_config; do test -x "$pg/$name" || { echo "Missing $pg/$name; run Gate 0 first" >&2; exit 1; }; done
[[ $(id -u) != 0 ]] || { echo 'Run as a non-root WSL user' >&2; exit 1; }
"$python" -c 'import psycopg, cryptography, numpy, ortools'
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster "r04-$compression" 55494
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark"
"$python" -u "$repo/integration/r04/live.py" --repo "$repo" --data "$pgdata" --out "$logs/results.json" --repeats "$repeats" --wal-compression "$compression" 2>&1 | tee "$logs/comparison.log"
