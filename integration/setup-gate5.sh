#!/usr/bin/env bash
set -euo pipefail

workspace=$(realpath "${1:?usage: setup-gate5.sh /path/to/build-workspace}")
repo=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$workspace/logs/gate5" "$workspace/gate5-downloads"
venv=${GATE5_VENV:-$workspace/bench-venv}
python3 -m venv --without-pip "$venv"

# Bootstrap the installer into the isolated environment from its PyPI release digest.
wheel=$(python3 - "$workspace/gate5-downloads" <<'PY'
import hashlib
import json
from pathlib import Path
import sys
from urllib.request import urlopen

with urlopen('https://pypi.org/pypi/pip/25.2/json', timeout=30) as response:
    release = json.load(response)
item, = (entry for entry in release['urls'] if entry['filename'] == 'pip-25.2-py3-none-any.whl')
path = Path(sys.argv[1]) / item['filename']
if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != item['digests']['sha256']:
    with urlopen(item['url'], timeout=30) as response:
        content = response.read()
    if hashlib.sha256(content).hexdigest() != item['digests']['sha256']:
        raise SystemExit('pip wheel checksum mismatch')
    path.write_bytes(content)
print(path)
PY
)
export PYTHONPATH=$wheel
index=(--index-url https://pypi.org/simple)
if [[ -n ${GATE5_WHEELHOUSE:-} ]]; then
    index=(--no-index --find-links "$GATE5_WHEELHOUSE")
fi
"$venv/bin/python" -m pip install --disable-pip-version-check \
    "${index[@]}" --only-binary=:all: -r "$repo/integration/benchmark/requirements.txt" \
    --report "$workspace/logs/gate5/dependency-install.json" > "$workspace/logs/gate5/dependency-install.log" 2>&1
"$venv/bin/python" -m pip freeze > "$workspace/logs/gate5/dependency-versions.txt"
