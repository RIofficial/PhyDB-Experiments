#!/usr/bin/env bash
set -euo pipefail
d=${PHYDB_RESULTS:-$HOME/phydb-results}
repo="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$repo"
export PYTHONPATH="$repo/postgresql"
"${GATE5_PYTHON:-python3}" integration/independent-baselines/fixture.py "$d/fixture" "$d/results/immudb-actual.jsonl" "$HOME/stage85/install-core/lib/libphydb_core.so.1" integration-logs/server-study/soak-logs/r08-endurance-0-snapshot/run/soak-results.json > "$d/results/common-physical-verification.json"
