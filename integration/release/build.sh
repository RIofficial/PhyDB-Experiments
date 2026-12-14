#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
source_prefix=$(realpath "$1")
workspace=$(bash "$repo/integration/server-study/setup.sh" "$source_prefix" | awk '/^Study workspace /{print $3}')
[[ -d $workspace && $workspace == "$HOME"/phydb-study.* ]]
cp -r "$repo/postgresql" "$workspace/pgext"
make -C "$workspace/pgext" -j4 PG_CONFIG="$workspace/install-pg/bin/pg_config" \
    PHYDB_CORE_PREFIX="$workspace/install-core" > "$workspace/build-release.log" 2>&1
make -C "$workspace/pgext" install PG_CONFIG="$workspace/install-pg/bin/pg_config" \
    PHYDB_CORE_PREFIX="$workspace/install-core" > "$workspace/install-release.log" 2>&1
make -C "$workspace/pgext/evidence" -j4 PG_CONFIG="$workspace/install-pg/bin/pg_config" \
    > "$workspace/build-evidence.log" 2>&1
make -C "$workspace/pgext/evidence" install PG_CONFIG="$workspace/install-pg/bin/pg_config" \
    > "$workspace/install-evidence.log" 2>&1
modules=$("$workspace/install-pg/bin/pg_config" --pkglibdir)
sha256sum "$modules/phydb.so" "$modules/phydb_evidence.so" "$modules/libphydb_core.so.1" > "$workspace/release-binaries.sha256"
printf 'Release workspace %s\n' "$workspace"