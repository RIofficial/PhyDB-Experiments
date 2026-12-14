#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
[[ $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_EVIDENCE_PREBUILT=1 PYTHONDONTWRITEBYTECODE=1
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster compact-verify 55532
"$pg/psql" -X -v ON_ERROR_STOP=1 -v evidence_version="${PHYDB_EVIDENCE_TEST_VERSION:-1.8}" \
    > "$logs/runtime.log" <<'SQL'
CREATE EXTENSION phydb;
CREATE EXTENSION phydb_evidence VERSION :'evidence_version';
SQL
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance"
"$GATE5_PYTHON" -u "$repo/integration/compact-costs/verify-packed.py" --psql "$pg/psql" \
  --library "$workspace/install-core/lib/libphydb_core.so.1" --repo "$repo" --out "$logs" |& tee "$logs/benchmark.log"
