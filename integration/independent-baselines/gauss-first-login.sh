#!/usr/bin/env bash
set -euo pipefail
umask 077
rt="$HOME/phydb-external-runtime"
export GAUSSHOME="$rt/gauss"
export LD_LIBRARY_PATH="$GAUSSHOME/lib:$rt/sysdeps/lib/x86_64-linux-gnu:$rt/sysdeps/usr/lib/x86_64-linux-gnu"
newpass="ExT!7$(openssl rand -hex 12)"
printf "ALTER ROLE phydbdev PASSWORD '%s';\n" "$newpass" |
    "$GAUSSHOME/bin/gsql" -d postgres -p 55603 -h "$rt/gauss-socket" -XqAt -v ON_ERROR_STOP=1
printf '%s\n' "$newpass" > "$rt/gauss-password"
bash "$(dirname "$0")/start.sh"
