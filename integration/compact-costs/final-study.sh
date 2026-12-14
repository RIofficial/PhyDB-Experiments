#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
study=$2
[[ $workspace == "$HOME"/phydb-study.* && $(id -u) != 0 ]]
export PHYDB_STUDY_RELEASE=1 PHYDB_EVIDENCE_PREBUILT=1 PHYDB_R16_COMMON_SOLVE=1
sha256sum -c "$workspace/release-binaries.sha256"

if [[ $study == 'serial' ]]; then
    bash "$repo/integration/compact-costs/screen.sh" "$workspace" --installed --wal-compression "${PHYDB_WAL_COMPRESSION:-off}" --repeats 3
    exit
fi

if [[ $study == 'pair' ]]; then
    arms=(phydb18 snapshot)
elif [[ $study == 'secondary' ]]; then
    arms=(phydb12 snapreuse phydb16 snapcodec phydb17)
else
    exit 2
fi
for ((repeat=0; repeat<3; repeat++)); do
    for ((position=0; position<${#arms[@]}; position++)); do
        arm=${arms[(position+repeat)%${#arms[@]}]}
        bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" 30 8 capped "compact-${PHYDB_WAL_COMPRESSION:-off}-$study-$repeat"
    done
done
