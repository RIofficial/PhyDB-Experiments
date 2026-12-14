#!/usr/bin/env bash
set -euo pipefail
workspace=$1
arm=$2
tag=$3
seconds=${4:-60}
export GATE5_PYTHON=${GATE5_PYTHON:-python3}
export PHYDB_EVIDENCE_PREBUILT=1 PHYDB_STUDY_RELEASE=1 PHYDB_STUDY_TRACE=1
export PHYDB_R16_COMMON_SOLVE=1 PHYDB_WAL_COMPRESSION=off
unset PHYDB_CLIENT_PROCESSES PHYDB_HISTORY_CPU_ISOLATION
bash integration/server-study/soak.sh "$workspace" "$arm" "$seconds" 8 capped "$tag"
