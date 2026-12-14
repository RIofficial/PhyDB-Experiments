#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: threaded-pairs.sh RELEASE_PREFIX RUN_TAG phydb113|phydb114|phydb115 [30|60]}")
tag=${2:?provide a unique run tag}
candidate=${3:-phydb113}
seconds=${4:-30}
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
[[ $tag =~ ^[a-z0-9-]+$ && $candidate =~ ^phydb11[345]$ && $seconds =~ ^(30|60)$ ]]
export PHYDB_EVIDENCE_PREBUILT=1 PHYDB_STUDY_RELEASE=1
export PHYDB_R16_COMMON_SOLVE=1 PHYDB_WAL_COMPRESSION=off
unset PHYDB_CLIENT_PROCESSES PHYDB_HISTORY_CPU_ISOLATION PHYDB_STUDY_TRACE

sha256sum -c "$workspace/release-binaries.sha256"
for round in {0..4}; do
    arms=(snapshot "$candidate")
    if ((round % 2)); then
        arms=("$candidate" snapshot)
    fi
    for arm in "${arms[@]}"; do
        bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" "$seconds" 8 capped "$tag-$round"
    done
done
sha256sum -c "$workspace/release-binaries.sha256"
