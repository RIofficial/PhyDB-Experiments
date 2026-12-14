#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: PHYDB_R05_ALLOW_INSTALL=1 r05.sh /path/to/DEDICATED-workspace}")
[[ ${PHYDB_R05_ALLOW_INSTALL:-0} == 1 && $(id -u) != 0 ]] || { echo 'Use a dedicated non-root PostgreSQL install prefix; explicitly set PHYDB_R05_ALLOW_INSTALL=1' >&2; exit 1; }
pg=$workspace/install-pg/bin
for bin in postgres pg_config initdb pg_ctl psql; do test -x "$pg/$bin" || { echo "Missing $pg/$bin" >&2; exit 1; }; done
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
"$python" -c 'import psycopg, numpy, cryptography'
work=$(mktemp -d "$workspace/r05-native.XXXXXX")
"$python" "$repo/integration/r05/prepare.py" "$work/src"
cmake -S "$work/src" -B "$work/build" -DCMAKE_BUILD_TYPE=Release -DPHYDB_STORAGE=OFF
cmake --build "$work/build" -j"${JOBS:-4}"
ctest --test-dir "$work/build" --output-on-failure
cmake --install "$work/build" --prefix "$work/core"
cp -r "$repo/postgresql" "$work/pgext"
mkdir -p "$workspace/logs/r05"
make -C "$work/pgext" -j"${JOBS:-4}" PHYDB_R05=1 PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$work/core" > "$workspace/logs/r05/core-build.log" 2>&1
make -C "$work/pgext" install PHYDB_R05=1 PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$work/core" > "$workspace/logs/r05/core-install.log" 2>&1
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster r05 55495
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark"
"$python" "$repo/integration/r05/live.py" --repo "$repo" --data "$pgdata" --out "$logs/control.json" | tee "$logs/control.log"
grep 'phydb R05 op=' "$logs/server.log" > "$logs/native-trace.log" || true
grep 'reason=1 ' "$logs/native-trace.log" > "$logs/native-cancellations.log" || true
if [[ ! -s "$logs/native-cancellations.log" ]]; then echo 'Native timeout not observed; timeout may have occurred outside native execution.' | tee "$logs/native-cancellation-status.txt"; else echo 'Native cancellation observed; inspect logs and compare status.' | tee "$logs/native-cancellation-status.txt"; fi
"$python" "$repo/postgresql/compare_native.py" --psql "$pg/psql" --core "$work/core/lib/libphydb_core.so.1" --fixture "$repo/tests/fixtures/format83.json" > "$logs/sql-comparison.log" 2>&1
