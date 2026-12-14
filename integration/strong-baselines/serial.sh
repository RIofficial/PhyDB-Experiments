#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
out=$(realpath "$2")
[[ -d $workspace && $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_LOG_ROOT="$out" PHYDB_EVIDENCE_PREBUILT=1 PYTHONDONTWRITEBYTECODE=1
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance:$repo/integration/r16"
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster strong-serial 55531
python=${GATE5_PYTHON:-python3}
"$python" -u "$repo/integration/strong-baselines/serial.py" "$repo" "$logs" |& tee "$logs/benchmark.log"
