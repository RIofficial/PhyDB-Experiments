#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
[[ $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_STUDY_RELEASE=1 PHYDB_EVIDENCE_PREBUILT=1 PHYDB_R16_COMMON_SOLVE=1
sha256sum -c "$workspace/release-binaries.sha256"
arms=(snapreuse phydb12 phydb17 snapshot phydb16 snapcodec)
for ((rep=0; rep<3; rep++)); do
    for ((i=0; i<6; i++)); do
        arm=${arms[(2*rep+i)%6]}
        bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" 30 8 capped "r16-pair-$rep"
    done
done