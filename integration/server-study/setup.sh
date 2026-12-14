#!/usr/bin/env bash
set -euo pipefail

source_prefix=$(realpath "${1:?usage: setup.sh /path/to/original-gate5-workspace}")
[[ $(id -u) != 0 ]]
"$source_prefix/install-pg/bin/postgres" --version | grep -Fx 'postgres (PostgreSQL) 18.7'
workspace=$(mktemp -d "$HOME/phydb-study.XXXXXX")
cp -a --reflink=auto "$source_prefix/install-pg" "$source_prefix/install-core" "$workspace/"
pg=$workspace/install-pg/bin
for query in bindir pkglibdir sharedir includedir-server pgxs; do
    path=$(realpath "$("$pg/pg_config" "--$query")")
    [[ $path == "$workspace/install-pg/"* && -e $path ]]
done
cmp "$workspace/install-core/lib/libphydb_core.so.1" "$workspace/install-pg/lib/postgresql/libphydb_core.so.1"
printf 'Study workspace %s\n' "$workspace"
