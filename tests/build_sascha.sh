#!/usr/bin/env bash
# Usage: bash tests/build_sascha.sh /absolute/path/to/empty-workdir
# Tested on Debian 13, GCC 14, CMake 3.31, Ninja, libvulkan-dev, libglm-dev
# (GLM 0.9.9.8), Python 3.12, curl and Mesa lavapipe. No X server required.
# This builds with -O0 for fast capture tests. Do not use FPS for performance.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "${1:?Supply an empty working directory}"
cd "$1"
if [[ -n "$(ls -A)" ]]; then
    echo 'Work directory must be empty' >&2
    exit 1
fi

rev=4415c09b08f3042d12c018944cc6641e1cca07d3
curl --retry 3 -fsSL "https://codeload.github.com/SaschaWillems/Vulkan/tar.gz/$rev" -o sascha.tar.gz
echo '5268c67d6073e7ff7f51dae7892fc60e510585326b3beaf5657f4d3fb1c4e045  sascha.tar.gz' | sha256sum -c -
mkdir src
tar -xzf sascha.tar.gz -C src --strip-components=1
python3 "$here/get_sascha_assets.py" "$PWD/assets"
rmdir src/assets
ln -s ../assets src/assets

# Share a precompiled header across entries with matching flags. Leave
# application code, device/extension requirements and rendering intact.
cat >>src/examples/CMakeLists.txt <<'CMAKE'

target_precompile_headers(triangle PRIVATE "${CMAKE_SOURCE_DIR}/base/vulkanexamplebase.h")
foreach(name IN LISTS EXAMPLES)
    if(NOT name MATCHES "^(triangle|computeheadless|renderheadless|texture3d|imgui)$")
        target_precompile_headers(${name} REUSE_FROM triangle)
    endif()
endforeach()
CMAKE
sed -n '/^set(EXAMPLES/,/^)/p' src/examples/CMakeLists.txt |
    sed '1d;$d;s/[[:space:]]//g' >names.txt
test "$(wc -l <names.txt)" -eq 101

cmake -S src -B build -G Ninja -DUSE_HEADLESS=ON -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_FLAGS_RELEASE='-O0 -DNDEBUG' -DCMAKE_C_FLAGS_RELEASE='-O0 -DNDEBUG'
ninja -C build -j "${JOBS:-4}" triangle computeheadless renderheadless
ninja -C build -k 0 -j "${JOBS:-4}"
while read -r name; do
    if [[ ! -x "build/bin/$name" ]]; then
        echo "Missing example: $name" >&2
        exit 1
    fi
done <names.txt
echo "Built 101 examples at $PWD/build/bin"
# One 160x90 frame through VK_EXT_headless_surface, no warmup or UI overlay:
# build/bin/triangle --benchmark --benchwarmup 0 --benchmarkframes 1 -w 160 -h 90 </dev/null
# computeheadless and renderheadless do not present. Run each with </dev/null.
