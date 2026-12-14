#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace="${PHYDB_WORKSPACE:?set PHYDB_WORKSPACE}"
tag=$1
experiment=$2
[[ $tag =~ ^[a-z0-9-]+$ && $experiment =~ ^(scale|mechanisms)$ && $(id -u) != 0 ]]
out="${PHYDB_RESULTS:-$HOME/phydb-results}/VLDB-supplement/$tag"
mkdir -p "$(dirname "$out")"
mkdir "$out"
export PHYDB_LOG_ROOT="$out" PHYDB_EVIDENCE_PREBUILT=1 PYTHONDONTWRITEBYTECODE=1
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance:$repo/integration/real-phy"
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster "$experiment" 55607
{
    gcc --version
    uname -a
    "$pg/postgres" --version
    sha256sum "$repo/tests/fixtures/format83.json"
    printf 'data_directory=%s\n' "$pgdata"
} > "$out/provenance.log"
"${GATE5_PYTHON:-python3}" -u "$repo/integration/vldb-supplement/$experiment.py" \
    "$out" "${@:3}" |& tee "$out/run.log"
sha256sum -c "$workspace/release-binaries.sha256" > "$out/frozen-binaries-after.log"
