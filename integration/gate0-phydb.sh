#!/usr/bin/env bash
set -euo pipefail

workspace=$(realpath "${1:?usage: gate0-phydb.sh /path/to/build-workspace}")
source_dir=$workspace/src/PhyDB-1.0
logs=$workspace/logs
jobs=${JOBS:-4}
mkdir -p "$logs"

set -x
{
    uname -srmo
    c++ --version
    clang++ --version
    cmake --version
    pkg-config --modversion sqlite3 openssl zlib
    /usr/bin/python3 -c 'import sys, numpy, cryptography; print(sys.version); print(numpy.__version__, cryptography.__version__)'
} > "$logs/phydb-environment.log"

cd "$source_dir"
sha256sum -c SHA256SUMS > "$logs/phydb-manifest.log"

cmake -S . -B "$workspace/build-full" -DCMAKE_BUILD_TYPE=Release \
    -DPython3_EXECUTABLE=/usr/bin/python3 > "$logs/phydb-full-configure.log" 2>&1
cmake --build "$workspace/build-full" --clean-first -j "$jobs" > "$logs/phydb-full-build.log" 2>&1
ctest --test-dir "$workspace/build-full" -V > "$logs/phydb-full-ctest.log" 2>&1

cmake -S . -B "$workspace/build-core" -DPHYDB_STORAGE=OFF \
    -DCMAKE_BUILD_TYPE=Release > "$logs/phydb-core-configure.log" 2>&1
cmake --build "$workspace/build-core" --clean-first -j "$jobs" > "$logs/phydb-core-build.log" 2>&1
ctest --test-dir "$workspace/build-core" -V > "$logs/phydb-core-ctest.log" 2>&1
cmake --install "$workspace/build-core" --prefix "$workspace/install-core" > "$logs/phydb-core-install.log" 2>&1
ldd "$workspace/install-core/lib/libphydb_core.so.1" > "$logs/phydb-core-ldd.log"
cc -UNDEBUG "$source_dir/tests/abi_smoke.c" -I"$workspace/install-core/include/phydb" \
    -L"$workspace/install-core/lib" -Wl,-rpath,"$workspace/install-core/lib" \
    -lphydb_core -o "$workspace/installed-smoke" > "$logs/phydb-core-installed-build.log" 2>&1
"$workspace/installed-smoke" > "$logs/phydb-core-installed-test.log" 2>&1

# The C smoke executable loads the instrumented C++ shared library.
cmake -S . -B "$workspace/build-san" -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
    -DCMAKE_EXE_LINKER_FLAGS=-fsanitize-link-c++-runtime -DCMAKE_C_STANDARD_LIBRARIES=-lstdc++ \
    -DPHYDB_SANITIZE=ON -DPHYDB_PYTHON_TESTS=OFF -DCMAKE_BUILD_TYPE=Debug > "$logs/phydb-san-configure.log" 2>&1
cmake --build "$workspace/build-san" --clean-first -j "$jobs" > "$logs/phydb-san-build.log" 2>&1
ASAN_OPTIONS=detect_leaks=1:quarantine_size_mb=16 UBSAN_OPTIONS=halt_on_error=1 \
    ctest --test-dir "$workspace/build-san" -V > "$logs/phydb-san-ctest.log" 2>&1
sha256sum tests/fixtures/format83.json > "$logs/phydb-golden-sha256.log"
