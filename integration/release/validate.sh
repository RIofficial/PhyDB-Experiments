#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: validate.sh RELEASE_PREFIX}")
[[ $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_STUDY_RELEASE=1 PHYDB_EVIDENCE_PREBUILT=1
sha256sum -c "$workspace/release-binaries.sha256"
arms=(phydb12 snapshot phydb16)
for ((repeat=0; repeat<3; repeat++)); do
    for ((slot=0; slot<3; slot++)); do
        arm=${arms[(repeat+slot)%3]}
        bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" 30 8 capped "r14-pair-$repeat"
    done
done
bash "$repo/integration/server-study/soak.sh" "$workspace" phydb16 300 8 capped r15-final
sha256sum -c "$workspace/release-binaries.sha256"