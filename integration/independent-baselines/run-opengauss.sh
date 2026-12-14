#!/usr/bin/env bash
set -euo pipefail
d=${PHYDB_RESULTS:-$HOME/phydb-results}
cd "$(cd "$(dirname "$0")/../.." && pwd)"
exec "${GATE5_PYTHON:-python3}" integration/independent-baselines/gauss-replay.py "$d/fixture" "$d/results" "$HOME/phydb-external-runtime/gauss-socket" > "$d/results/opengauss-run.json" 2>"$d/results/opengauss-client.log"
