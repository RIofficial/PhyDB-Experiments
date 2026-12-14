#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: gate4.sh /path/to/build-workspace}")
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster gate4 55488

cp -r "$repo/postgresql" "$run_dir/compute"
make -C "$run_dir/compute" PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$workspace/install-core" \
    > "$logs/compute-build.log" 2>&1
make -C "$run_dir/compute" install PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$workspace/install-core" \
    > "$logs/compute-install.log" 2>&1

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
SELECT version();
CREATE EXTENSION phydb VERSION '1.0';
CREATE EXTENSION phydb_evidence VERSION '1.1';
CREATE DATABASE phydb_plan_fresh;
\connect phydb_plan_fresh
CREATE EXTENSION phydb;
CREATE EXTENSION phydb_evidence;
SELECT extname, extversion FROM pg_extension WHERE extname IN ('phydb','phydb_evidence') ORDER BY extname;
\connect postgres
SQL

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql" /usr/bin/python3 -u regress_planner.py \
    --psql "$pg/psql" --fixture "$repo/tests/fixtures/format83.json" --logs "$logs" > "$logs/regression.log" 2>&1
