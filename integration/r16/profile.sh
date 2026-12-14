#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
frozen=$(realpath "$1")
shift
workspace=$(bash "$repo/integration/server-study/setup.sh" "$frozen" | awk '/^Study workspace /{print $3}')
[[ -d $workspace && $workspace == "$HOME"/phydb-study.* ]]
pg="$workspace/install-pg/bin"
module_dir=$("$pg/pg_config" --pkglibdir)
for module in phydb.so phydb_evidence.so libphydb_core.so.1; do
    cmp "$module_dir/$module" "$frozen/install-pg/lib/postgresql/$module"
done
sha256sum "$module_dir/phydb.so" "$module_dir/phydb_evidence.so" "$module_dir/libphydb_core.so.1" > "$workspace/release-binaries.sha256"
export PHYDB_EVIDENCE_PREBUILT=1
export PHYDB_LOG_ROOT="$workspace/logs"
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster r16-profile 55509
"$pg/psql" -X -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET shared_preload_libraries='pg_stat_statements','auto_explain'"
"$pg/pg_ctl" -D "$pgdata" -l "$logs/server.log" -m fast -w restart
printf 'R16 profile prefix %s\n' "$workspace"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/performance"
"${GATE5_PYTHON:-$frozen/bench-venv/bin/python}" -u "$repo/integration/r16/profile.py" --repo "$repo" --data "$pgdata" --out "$logs" "$@" 2>&1 | tee "$logs/benchmark.log"