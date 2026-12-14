#!/usr/bin/env bash
set -euo pipefail
runtime="$HOME/phydb-external-runtime"
cd "${PHYDB_RESULTS:-$HOME/phydb-results}/downloads"
apt-get download libaio1
lib=$(find . -maxdepth 1 -name 'libaio1_*_amd64.deb' -print -quit)
[[ -n $lib ]]
mkdir -p "$runtime/sysdeps"
dpkg-deb -x "$lib" "$runtime/sysdeps"
export GAUSSHOME="$runtime/gauss"
export LD_LIBRARY_PATH="$GAUSSHOME/lib:$runtime/sysdeps/lib/x86_64-linux-gnu:$runtime/sysdeps/usr/lib/x86_64-linux-gnu"
"$GAUSSHOME/bin/gaussdb" --version
"$GAUSSHOME/bin/gs_initdb" --help | head -48
