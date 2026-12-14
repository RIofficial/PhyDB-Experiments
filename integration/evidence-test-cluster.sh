#!/usr/bin/env bash

# Source from an evidence gate driver. The gate owns this cluster and install prefix.
start_evidence_cluster() {
    local gate=$1 test_port=$2 module_dir
    pg=$workspace/install-pg/bin
    logs=${PHYDB_LOG_ROOT:-$workspace/logs}/$gate
    mkdir -p "$logs"
    run_dir=$(mktemp -d "$workspace/pg-$gate.XXXXXX")
    cp -r "$repo/postgresql/evidence" "$run_dir/extension"
    cd "$run_dir/extension"

    export LC_ALL=C.UTF-8
    export TZ=UTC
    export PGHOST=$run_dir
    export PGPORT=$test_port
    export PGUSER=$(id -un)
    export PGDATABASE=postgres
    unset LD_LIBRARY_PATH

    if [[ ${PHYDB_EVIDENCE_PREBUILT:-0} == 1 ]]; then
        sha256sum -c "$workspace/release-binaries.sha256" > "$logs/binaries.log"
    else
        make PG_CONFIG="$pg/pg_config" > "$logs/build.log" 2>&1
        make install PG_CONFIG="$pg/pg_config" > "$logs/install.log" 2>&1
    fi
    module_dir=$("$pg/pg_config" --pkglibdir)
    ldd "$module_dir/phydb_evidence.so" > "$logs/ldd.log"
    if grep -E 'not found|libphydb_storage|libsqlite3' "$logs/ldd.log"; then
        echo 'Unexpected evidence module dependency' >&2
        return 1
    fi

    pgdata=$run_dir/data
    "$pg/initdb" -D "$pgdata" --locale=C.UTF-8 --encoding=UTF8 --auth-local=trust \
        --auth-host=scram-sha-256 > "$logs/initdb.log" 2>&1
    local extra=""
    if [[ -n ${PHYDB_CLUSTER_MAX_CONNECTIONS:-} ]]; then
        [[ $PHYDB_CLUSTER_MAX_CONNECTIONS =~ ^[0-9]+$ ]] || return 1
        extra="-c max_connections=$PHYDB_CLUSTER_MAX_CONNECTIONS"
    fi
    "$pg/pg_ctl" -D "$pgdata" -l "$logs/server.log" \
        -o "-c listen_addresses='' -k '$run_dir' -p $PGPORT $extra" -w start > "$logs/start.log" 2>&1
    trap '"$pg/pg_ctl" -D "$pgdata" -m fast -w stop > "$logs/stop.log" 2>&1' EXIT
}
