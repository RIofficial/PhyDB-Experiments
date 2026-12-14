#!/usr/bin/env bash
set -euo pipefail
workspace=$1
repo=$PWD
trace="$repo/integration-logs/publish-spike"
one_run() {
    local arm=$1 tag=$2 wal_method=$3 monitor
    python3 "$trace/trace-sync.py" "$workspace" "$tag" "$arm" natural &
    monitor=$!
    if ! runuser -u phydbdev -- env "PHYDB_TRACE_WAL_SYNC_METHOD=$wal_method"          bash "$trace/trace-run.sh" "$workspace" "$arm" "$tag" 45; then
        kill "$monitor" 2>/dev/null || true
        wait "$monitor" 2>/dev/null || true
        return 1
    fi
    wait "$monitor"
}
one_run snapshot pubspike-natural-snapshot fdatasync
one_run phydb115 pubspike-wal-fsync fsync
one_run phydb115 pubspike-wal-fdatasync fdatasync
