#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: candidates.sh STUDY_WORKSPACE [repeats]}")
repeats=${2:-3}
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
[[ $repeats =~ ^[1-9]$ ]]
cmp "$workspace/install-core/lib/libphydb_core.so.1" "$workspace/install-pg/lib/postgresql/libphydb_core.so.1"
mkdir -p "$workspace/logs"
status=0
for stage in r03 r04; do
    for wal in off pglz; do
        if bash "$repo/integration/$stage.sh" "$workspace" "$repeats" "$wal"; then
            printf '%s %s passed\n' "$stage" "$wal" | tee -a "$workspace/logs/candidate-status.log"
        else
            rc=$?
            printf '%s %s failed (status %d)\n' "$stage" "$wal" "$rc" | tee -a "$workspace/logs/candidate-status.log"
            status=1
        fi
    done
done
exit "$status"
