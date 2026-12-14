#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: gate1.sh /path/to/build-workspace}")
pg=$workspace/install-pg/bin
core=$workspace/install-core
logs=$workspace/logs
mkdir -p "$logs"
run_dir=$(mktemp -d "$workspace/pg-gate1.XXXXXX")
cp -r "$repo/postgresql" "$run_dir/extension"
cd "$run_dir/extension"

export LC_ALL=C.UTF-8
export TZ=UTC
export PGHOST=$run_dir
export PGPORT=55485
export PGUSER=$(id -un)
export PGDATABASE=postgres
unset LD_LIBRARY_PATH
set -x

make -j"${JOBS:-4}" PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$core" > "$logs/pg-phydb-build.log" 2>&1
make install PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$core" > "$logs/pg-phydb-install.log" 2>&1
module_dir=$("$pg/pg_config" --pkglibdir)
readelf -d "$module_dir/phydb.so" > "$logs/pg-phydb-elf.log"
ldd "$module_dir/phydb.so" > "$logs/pg-phydb-ldd.log"
grep -F "libphydb_core.so.1 => $module_dir/libphydb_core.so.1" "$logs/pg-phydb-ldd.log"
if grep -E 'not found|libphydb_storage|libsqlite3|libssl|libcrypto|libz\.so' "$logs/pg-phydb-ldd.log"; then
    echo 'Unexpected module dependency' >&2
    exit 1
fi

pgdata=$run_dir/data
"$pg/initdb" -D "$pgdata" --locale=C.UTF-8 --encoding=UTF8 --auth-local=trust \
    --auth-host=scram-sha-256 > "$logs/pg-phydb-initdb.log" 2>&1
"$pg/pg_ctl" -D "$pgdata" -l "$logs/pg-phydb-server.log" \
    -o "-c listen_addresses='' -k '$run_dir' -p $PGPORT" -w start > "$logs/pg-phydb-start.log" 2>&1
trap '"$pg/pg_ctl" -D "$pgdata" -m fast -w stop > "$logs/pg-phydb-stop.log" 2>&1' EXIT

if ! make installcheck PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$core" > "$logs/pg-phydb-regress.log" 2>&1; then
    cp regression.diffs "$logs/pg-phydb-regression.diffs"
    cp results/phydb.out "$logs/pg-phydb-regression-output.log"
    exit 1
fi
cp results/phydb.out "$logs/pg-phydb-regression-output.log"

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/pg-phydb-runtime.log" 2>&1 <<'SQL'
SELECT version();
CREATE EXTENSION phydb;
SELECT extname, extversion FROM pg_extension WHERE extname = 'phydb';
WITH model(o,x,f,e,l,h) AS (VALUES (ARRAY[0,3,6],ARRAY[0,1,2,0,1,2],ARRAY[4,0,8,4,0,8],ARRAY[0,1,1,1],ARRAY[0,0],ARRAY[2,2])),
     solved AS MATERIALIZED (SELECT *, phydb_solve(o,x,f,e,l,h) AS proof FROM model)
SELECT proof, phydb_verify(o,x,f,e,l,h,proof) AS verified,
       phydb_result(o,x,f,e,l,h,proof) AS result FROM solved;
SQL

python3 compare_native.py --psql "$pg/psql" --core "$core/lib/libphydb_core.so.1" \
    --fixture "$repo/tests/fixtures/format83.json" > "$logs/pg-phydb-native-comparison.log" 2>&1

"$pg/psql" -X > "$logs/pg-phydb-timeout.log" 2>&1 <<'SQL'
SET statement_timeout = '10ms';
SELECT count(phydb_solve(ARRAY[0,2], ARRAY[0,1], ARRAY[0,i], ARRAY[]::bigint[], ARRAY[0], ARRAY[1]))
FROM generate_series(1,1000000) AS i;
\echo timeout_sqlstate=:SQLSTATE
RESET statement_timeout;
SELECT phydb_result(ARRAY[0,1],ARRAY[0],ARRAY[0],ARRAY[]::bigint[],ARRAY[0],ARRAY[0],
                    phydb_solve(ARRAY[0,1],ARRAY[0],ARRAY[0],ARRAY[]::bigint[],ARRAY[0],ARRAY[0])) AS after_timeout;
\echo recovery_sqlstate=:SQLSTATE
SQL
grep -Fx 'timeout_sqlstate=57014' "$logs/pg-phydb-timeout.log"
grep -Fx 'recovery_sqlstate=00000' "$logs/pg-phydb-timeout.log"
