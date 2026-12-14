#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: soak-pair.sh STUDY_WORKSPACE smoke|saturated|endurance [seconds]}")
profile=${2:?select a profile}
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
log=$workspace/soak-logs
mkdir -p "$log"
case "$profile" in
    smoke) seconds=${3:-5}; mode=capped; trials=(phydb12 snapshot);;
    saturated) seconds=${3:-30}; mode=saturated; trials=(phydb12 snapshot snapshot phydb12);;
    endurance) seconds=${3:-1800}; mode=capped; trials=(snapshot phydb12);;
    *) echo 'Unknown paired profile' >&2; exit 2;;
esac
status="$log/$profile.status.tsv"
[[ ! -e $status ]]
for i in "${!trials[@]}"; do
    arm=${trials[i]}
    printf '%s\tSTART\t%s\t%s\n' "$(date -u +%FT%TZ)" "$arm" "$seconds" | tee -a "$status"
    if bash "$repo/integration/server-study/soak.sh" "$workspace" "$arm" "$seconds" 8 "$mode" "$profile-$i"; then
        printf '%s\tPASS\t%s\t%s\n' "$(date -u +%FT%TZ)" "$arm" "$seconds" | tee -a "$status"
    else
        result=$?
        printf '%s\tFAIL\t%s\t%s\n' "$(date -u +%FT%TZ)" "$arm" "$result" | tee -a "$status"
        exit "$result"
    fi
done
