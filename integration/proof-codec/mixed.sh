#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
compression=$2
repeats=$3
candidate=${4:-phydb19}
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
[[ $compression == off || $compression == pglz ]]
[[ $repeats == 3 || $repeats == 5 ]]
[[ $candidate == phydb19 || $candidate == phydb110 || $candidate == phydb111 || $candidate == phydb112 ]]
export PHYDB_WAL_COMPRESSION="$compression" PHYDB_R16_COMMON_SOLVE=1
export PHYDB_STUDY_RELEASE=1 PHYDB_EVIDENCE_PREBUILT=1
sha256sum -c "$workspace/release-binaries.sha256"
for ((rep=0; rep<repeats; rep++)); do
    if ((rep % 2 == 0)); then
        arms=(snapshot "$candidate")
    else
        arms=("$candidate" snapshot)
    fi
    for arm in "${arms[@]}"; do
        bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" 30 8 capped "proof-$compression-${PHYDB_PAIR_LABEL:-pair}-$rep"
    done
done
