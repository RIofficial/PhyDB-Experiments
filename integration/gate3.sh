#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: gate3.sh /path/to/build-workspace}")
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster gate3 55487

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 <<'SQL'
SELECT version();
CREATE EXTENSION phydb;
CREATE ROLE phydb_default_grant_probe LOGIN;
ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, DELETE ON TABLES TO phydb_default_grant_probe;
ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO phydb_default_grant_probe;
CREATE EXTENSION phydb_evidence VERSION '1.0';
GRANT USAGE ON SCHEMA phydb_evidence TO phydb_default_grant_probe;
CREATE DATABASE phydb_fresh_install;
\connect phydb_fresh_install
CREATE EXTENSION phydb;
CREATE EXTENSION phydb_evidence VERSION '1.1';
SELECT extname, extversion FROM pg_extension WHERE extname = 'phydb_evidence';
\connect postgres
SELECT extname, extversion FROM pg_extension WHERE extname = 'phydb_evidence';
SQL

release_args=()
case "${PHYDB_EVIDENCE_TEST_VERSION:-1.1}" in
    1.6|1.7|1.8|1.9|1.10|1.11|1.12|1.13|1.14|1.15) release_args+=(--release-version "$PHYDB_EVIDENCE_TEST_VERSION");;
esac
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/postgresql" "${GATE5_PYTHON:-/usr/bin/python3}" -u regress_checkpoint.py --psql "$pg/psql" \
    --core "$workspace/install-core/lib/libphydb_core.so.1" --fixture "$repo/tests/fixtures/format83.json" \
    --data "$pgdata" --server-log "$logs/server.log" "${release_args[@]}" > "$logs/regression.log" 2>&1
