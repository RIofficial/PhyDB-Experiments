#!/usr/bin/env bash
set -euo pipefail
r="$HOME/phydb-external-runtime"
d=${PHYDB_RESULTS:-$HOME/phydb-results}
exec "$r/bin/immu-replay" "$d/fixture" "$d/results" "$r/immu-client" "$r/immu-password" > "$d/results/immudb-run.json" 2>"$d/results/immudb-client.log"
