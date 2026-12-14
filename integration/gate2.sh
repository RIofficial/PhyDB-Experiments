#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
workspace=$(realpath "${1:?usage: gate2.sh /path/to/build-workspace}")
source "$repo/integration/evidence-test-cluster.sh"
set -x
start_evidence_cluster gate2 55486

"$pg/psql" -X -v ON_ERROR_STOP=1 > "$logs/runtime.log" 2>&1 -v evidence_version="${PHYDB_EVIDENCE_TEST_VERSION:-1.0}" <<'SQL'
SELECT version();
CREATE EXTENSION phydb;
CREATE ROLE phydb_default_grant_probe LOGIN;
ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, DELETE ON TABLES TO phydb_default_grant_probe;
ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO phydb_default_grant_probe;
CREATE EXTENSION phydb_evidence VERSION :'evidence_version';
GRANT USAGE ON SCHEMA phydb_evidence TO phydb_default_grant_probe;
SELECT extname, extversion FROM pg_extension WHERE extname IN ('phydb', 'phydb_evidence') ORDER BY extname;
SQL

python3 -u regress.py --psql "$pg/psql" --fixture "$repo/tests/fixtures/format83.json" > "$logs/regression.log" 2>&1
"$pg/pg_ctl" -D "$pgdata" -l "$logs/server.log" -m fast -w restart > "$logs/restart.log" 2>&1
python3 -u regress.py --psql "$pg/psql" --fixture "$repo/tests/fixtures/format83.json" \
    --after-restart > "$logs/restart-regression.log" 2>&1
