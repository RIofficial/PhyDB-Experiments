#!/usr/bin/env bash
set -euo pipefail
cd "$HOME/phydb-immudb-v1.9.7"
mkdir -p "$HOME/phydb-external-runtime/bin"
export GOPROXY=https://goproxy.cn
export GOMAXPROCS=4
go build -mod=readonly -o "$HOME/phydb-external-runtime/bin/immudb" ./cmd/immudb
