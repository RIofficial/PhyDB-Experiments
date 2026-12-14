#!/usr/bin/env bash
set -euo pipefail
package="$HOME/phydb-external-runtime/opengauss/usr/opengauss/openGauss-Server-6.0.1-Ubuntu22.04-x86_64.tar.bz2"
dest="$HOME/phydb-external-runtime/gauss"
mkdir -p "$dest"
tar -xjf "$package" -C "$dest"
find "$dest" -maxdepth 3 -type f | head -25
