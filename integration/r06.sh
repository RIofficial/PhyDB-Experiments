#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: PHYDB_R06_ALLOW_INSTALL=1 r06.sh /path/to/DEDICATED-workspace [mode 0|1|2] [repeats]}")
mode=${2:-2}; repeats=${3:-3}
[[ $mode =~ ^[012]$ ]] || exit 1
[[ ${PHYDB_R06_ALLOW_INSTALL:-0} == 1 && $(id -u) != 0 ]] || { echo 'Use an inactive dedicated PostgreSQL installation; explicitly opt in.' >&2; exit 1; }
pg=$workspace/install-pg/bin
for bin in postgres pg_config initdb pg_ctl psql; do test -x "$pg/$bin" || { echo "Missing $pg/$bin" >&2; exit 1; }; done
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
"$python" -c 'import psycopg, numpy, cryptography, ortools'
work=$(mktemp -d "$workspace/r06-native.XXXXXX")
"$python" "$repo/integration/r06/prepare.py" "$work/src" "$mode"
cmake -S "$work/src" -B "$work/build" -DCMAKE_BUILD_TYPE=Release -DPHYDB_STORAGE=OFF
cmake --build "$work/build" -j"${JOBS:-4}"
ctest --test-dir "$work/build" --output-on-failure
cmake --install "$work/build" --prefix "$work/core"
# Existing server must be stopped before this script; backups restored on EXIT.
module_dir=$("$pg/pg_config" --pkglibdir)
for name in phydb.so libphydb_core.so.1; do test -f "$module_dir/$name" && cp -a "$module_dir/$name" "$work/$name" || { echo 'Gate 1 normal installation required' >&2; exit 1; }; done
restore() { for name in phydb.so libphydb_core.so.1; do cp -a "$work/$name" "$module_dir/$name"; done; }
trap restore EXIT
cp -r "$repo/postgresql" "$work/pgext"
mkdir -p "${PHYDB_LOG_ROOT:-$workspace/logs}/r06-$mode"
make -C "$work/pgext" -j"${JOBS:-4}" PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$work/core" > "${PHYDB_LOG_ROOT:-$workspace/logs}/r06-$mode/core-build.log" 2>&1
make -C "$work/pgext" install PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$work/core" > "${PHYDB_LOG_ROOT:-$workspace/logs}/r06-$mode/core-install.log" 2>&1
(
 source "$repo/integration/evidence-test-cluster.sh"
 start_evidence_cluster "r06-$mode" 55496
 export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql:$repo/integration/benchmark"
 "$python" "$repo/integration/r06/live.py" --repo "$repo" --data "$pgdata" --out "$logs/results.json" --mode "$mode" --no-transfer "$work/src/no_transfer.sql" --repeats "$repeats" 2>&1 | tee "$logs/comparison.log"
)
