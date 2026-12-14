#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
tag=$1
[[ $tag =~ ^[a-z0-9-]+$ && $(id -u) != 0 ]]
workspace="${PHYDB_WORKSPACE:?set PHYDB_WORKSPACE}"
runtime="$HOME/phydb-external-runtime"
out="${PHYDB_RESULTS:-$HOME/phydb-results}/final-$tag"
mkdir "$out"
export PHYDB_LOG_ROOT="$out" PHYDB_EVIDENCE_PREBUILT=1 PYTHONDONTWRITEBYTECODE=1
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance:$repo/integration/real-phy:$repo/integration/r08"
source "$repo/integration/evidence-test-cluster.sh"
export PHYDB_CLUSTER_MAX_CONNECTIONS=24
start_evidence_cluster external-final 55604
core="$workspace/install-pg/lib/postgresql/libphydb_core.so.1"
sha256sum "$repo/integration-logs/gate5/history-inputs.json" \
          "$repo/integration-logs/real-phy/measurements.json" \
          "$repo/tests/fixtures/format83.json" > "$out/workload-inputs.sha256"
{
    gcc --version
    go version
    uname -a
    lscpu
} > "$out/versions-and-hardware.txt"
"${GATE5_PYTHON:-python3}" -u "$repo/integration/independent-baselines/final_compare.py" \
    --repo "$repo" --out "$out" --runtime "$runtime" --states "$runtime/final-$tag-states" \
    --core "$core" --tag "$tag" "${@:2}" |& tee "$out/run.log"
sha256sum -c "$workspace/release-binaries.sha256" > "$out/frozen-binaries-after.log"
