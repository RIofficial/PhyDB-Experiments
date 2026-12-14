#!/usr/bin/env bash
set -euo pipefail
umask 077
runtime="$HOME/phydb-external-runtime"
out=${PHYDB_RESULTS:-$HOME/phydb-results}
mkdir -p "$runtime"/{gauss-socket,gauss-logs,immu,immu-client}
export GAUSSHOME="$runtime/gauss"
export GSLOG="$runtime/gauss-logs"
export LD_LIBRARY_PATH="$GAUSSHOME/lib:$runtime/sysdeps/lib/x86_64-linux-gnu:$runtime/sysdeps/usr/lib/x86_64-linux-gnu"
if [[ ! -f "$runtime/gauss-password" ]]; then
    printf 'PhY!9%s\n' "$(openssl rand -hex 20)" > "$runtime/gauss-password"
fi
if [[ ! -f "$runtime/gauss-data/PG_VERSION" ]]; then
    "$GAUSSHOME/bin/gs_initdb" -D "$runtime/gauss-data" --nodename=phydbbaseline         --auth-local=trust --auth-host=sha256 --locale=C -E UTF8 --pwfile="$runtime/gauss-password"         > "$out/opengauss-init.log" 2>&1
    cat >> "$runtime/gauss-data/postgresql.conf" <<EOF
listen_addresses = ''
port = 55603
unix_socket_directory = '$runtime/gauss-socket'
shared_buffers = '128MB'
max_connections = 24
fsync = on
synchronous_commit = on
full_page_writes = on
EOF
fi
sed -i "s/^listen_addresses = ''$/listen_addresses = '127.0.0.1'/" "$runtime/gauss-data/postgresql.conf"
if ! "$GAUSSHOME/bin/gs_ctl" status -D "$runtime/gauss-data" > /dev/null 2>&1; then
    "$GAUSSHOME/bin/gs_ctl" start -D "$runtime/gauss-data" -Z single_node -w -l "$out/opengauss-server.log"
fi
"$GAUSSHOME/bin/gsql" -d postgres -p 55603 -h "$runtime/gauss-socket" -XqAt -v ON_ERROR_STOP=1     -c 'SELECT version(); SHOW fsync; SHOW synchronous_commit; SHOW full_page_writes;'
if [[ ! -f "$runtime/immu-password" ]]; then
    printf '%s\n' "$(openssl rand -hex 24)" > "$runtime/immu-password"
fi
cat > "$runtime/immudb.toml" <<EOF
dir = '$runtime/immu'
address = '127.0.0.1'
port = 55602
synced = true
web-server = false
metrics-server = false
admin-password = '$(cat "$runtime/immu-password")'
EOF
if ! ss -Hln 'sport = :55602' | grep -q '127.0.0.1:55602'; then
    nohup "$runtime/bin/immudb" --config "$runtime/immudb.toml" > "$out/immudb-server.log" 2>&1 < /dev/null &
    echo $! > "$runtime/immu.pid"
fi
for _ in {1..30}; do
    if ss -Hln 'sport = :55602' | grep -q '127.0.0.1:55602'; then
        exit 0
    fi
    sleep .25
done
exit 1
