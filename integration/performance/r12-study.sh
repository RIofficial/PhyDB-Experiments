#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
workspace=$(realpath "${1:?usage: r12-study.sh DEDICATED_STUDY_PREFIX}")
[[ $(id -u) != 0 && $workspace == "$HOME"/phydb-study.* ]]
pg=$workspace/install-pg/bin
[[ $(realpath "$("$pg/pg_config" --pkglibdir)") == "$workspace/install-pg/"* ]]
python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
work=$(mktemp -d "$workspace/r12-build.XXXXXX")
export PHYDB_LOG_ROOT="$work/logs"
if [[ ${PHYDB_STUDY_RELEASE:-0} != 1 ]]; then
    cp -r "$repo/postgresql" "$work/pgext"
    make -C "$work/pgext" -j4 PHYDB_R12=1 PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$workspace/install-core" > "$work/build.log" 2>&1
    make -C "$work/pgext" install PHYDB_R12=1 PG_CONFIG="$pg/pg_config" PHYDB_CORE_PREFIX="$workspace/install-core" > "$work/install.log" 2>&1
fi
source "$repo/integration/evidence-test-cluster.sh"
start_evidence_cluster r12 55504
"$pg/psql" -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION phydb;' > "$logs/runtime.log"
"$pg/psql" -X -v ON_ERROR_STOP=1 -f "$repo/postgresql/performance/r12.sql" >> "$logs/runtime.log"
if [[ ${PHYDB_STUDY_RELEASE:-0} == 1 ]]; then
    release_version=${PHYDB_EVIDENCE_TEST_VERSION:-1.6}
    [[ $release_version == 1.6 || $release_version == 1.7 || $release_version == 1.8 || $release_version == 1.9 || $release_version == 1.10 || $release_version == 1.11 || $release_version == 1.12 || $release_version == 1.13 || $release_version == 1.14 || $release_version == 1.15 ]]
    "$pg/psql" -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION phydb_evidence VERSION '$release_version'" >> "$logs/runtime.log"
fi
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$repo/postgresql:$repo/integration/benchmark:$repo/integration/external-comparison:$repo/integration/real-phy"
arg=()
if [[ ${PHYDB_STUDY_RESIDENT_ONLY:-0} == 1 ]]; then arg+=(--resident-only); fi
"$python" -u "$repo/integration/performance/r12_study.py" --data "$pgdata" --repo "$repo" \
    --out "$logs" "${arg[@]}" 2>&1 | tee "$logs/benchmark.log"
if [[ -n ${PHYDB_MMWAVE_CLUSTERS:-} && ${PHYDB_STUDY_RESIDENT_ONLY:-0} != 1 ]]; then
    "$python" -u "$repo/integration/performance/mmwave_study.py" --data "$pgdata" --out "$logs" \
        --clusters "$PHYDB_MMWAVE_CLUSTERS" | tee "$logs/mmwave.log"
fi
printf 'R12 study result %s\n' "$logs"
