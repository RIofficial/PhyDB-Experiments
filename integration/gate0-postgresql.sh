#!/usr/bin/env bash
set -euo pipefail

workspace=$(realpath "${1:?usage: gate0-postgresql.sh /path/to/build-workspace}")
jobs=${JOBS:-8}
source_dir=$workspace/src/postgresql-18.7
prefix=$workspace/install-pg
logs=$workspace/logs
mkdir -p "$logs"

export LC_ALL=C.UTF-8
export TZ=UTC
set -x
{
    uname -srmo
    id
    cc --version
    bison --version
    flex --version
    perl -MIPC::Run -e 'print "IPC::Run $IPC::Run::VERSION\n"'
} > "$logs/pg-environment.log"

cd "$source_dir"
./configure --prefix="$prefix" --with-openssl --enable-tap-tests > "$logs/pg-configure.log" 2>&1
make -j"$jobs" world-bin > "$logs/pg-build.log" 2>&1
make -j"$jobs" install-world-bin > "$logs/pg-install.log" 2>&1
"$prefix/bin/pg_config" > "$logs/pg-config.log"
make -j"${TEST_JOBS:-4}" check-world > "$logs/pg-check-world.log" 2>&1
