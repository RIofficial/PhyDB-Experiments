#!/usr/bin/env bash
set -euo pipefail
root=${PHYDB_RESULTS:-$HOME/phydb-results}
runtime="$HOME/phydb-external-runtime"
mkdir -p "$runtime/opengauss"
pkg="$root/downloads/opengauss_6.0.0_amd64.deb"
printf '%s  %s\n' 954f1d790b0479fccfe60b64418cb4fb385830e729670ba1949e69a359ac90ed "$pkg" | sha256sum -c
dpkg-deb -x "$pkg" "$runtime/opengauss"
find "$runtime/opengauss" -type f \( -name gaussdb -o -name gs_initdb -o -name gsql -o -name gs_ctl -o -name postinst \) -print
