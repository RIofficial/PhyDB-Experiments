#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
runtime="$HOME/phydb-external-runtime"
cd "$HOME/phydb-immudb-v1.9.7"
[[ $(git rev-parse HEAD) = 6ac516b2236607f3afdfbd1cff7d0cb86f1cf1a9 ]]
gofmt "$repo/integration/independent-baselines/immu-bridge.go" > "$runtime/immu-bridge.go"
CGO_ENABLED=1 go build -mod=readonly -buildmode=c-shared -o "$runtime/bin/libimmu-bench.so" "$runtime/immu-bridge.go"
