#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "$1")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
export PHYDB_EVIDENCE_PREBUILT=1 PHYDB_STUDY_RELEASE=1
export PHYDB_R16_COMMON_SOLVE=1 PHYDB_WAL_COMPRESSION=off
sha256sum -c "$workspace/release-binaries.sha256"
label=thread
if [[ ${PHYDB_CLIENT_PROCESSES:-0} == 1 ]]; then
    label=process
fi
orders=(
    'snapshot phydb112 phydb111'
    'phydb112 phydb111 snapshot'
    'phydb111 snapshot phydb112'
    'phydb112 phydb111 snapshot'
    'snapshot phydb111 phydb112'
)
for round in "${!orders[@]}"; do
    read -r -a arms <<< "${orders[$round]}"
    for arm in "${arms[@]}"; do
        bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" 30 8 capped "tail-$label-$round"
    done
done
