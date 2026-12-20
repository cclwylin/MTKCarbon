#!/usr/bin/env bash
# GFXBench 89aa956f, Linux x86-64 developer CLI. Invoked with the extracted
# package containing START-HERE.md, extras/ and gfxbench/, then a build path.
# Debian 13 dependencies: build-essential python3 cmake ninja-build bison m4
# patch libpoco-dev zlib1g-dev libpng-dev libx11-dev libxext-dev libxcb1-dev
# libxcb-keysyms1-dev libegl-dev libgles-dev libgl-dev libvulkan-dev.
# Verify SHA256SUMS.txt on a clean source package before applying patches.
# Fetch the original scene first with python3 extras/fetch-data.py aztec.
set -euo pipefail
if [[ $# != 2 ]]; then
    echo "usage: $0 GFXBench-5-89aa956f BUILD_DIR" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$1" && pwd)
mkdir -p "$2"
build=$(cd "$2" && pwd)
src="$root/gfxbench"
pkg="$build/tfw-pkg"
cd "$root"
python3 extras/restore-images.py
python3 extras/fetch-data.py aztec --verify-only
for change in extras/linux.patch "$here/time.patch" "$here/headless.patch"; do
    if patch -d "$src" -p1 -N --dry-run --batch < "$change" >/dev/null; then
        patch -d "$src" -p1 -N --batch < "$change"
    elif ! patch -d "$src" -p1 -R --dry-run --batch < "$change" >/dev/null; then
        echo "incompatible source or incomplete patch $change" >&2
        exit 1
    fi
done

# Optionally use a local prefix extracted from Debian packages with dpkg-deb -x.
deps=${AZTEC_DEPS:-/usr}
sdk=${VULKAN_SDK:-/usr}
multi=$(gcc -print-multiarch)
export VULKAN_LIB_PATH=${VULKAN_LIB_PATH:-"$sdk/lib/$multi"}
export CPATH="$deps/include:$sdk/include${CPATH:+:$CPATH}"
export LIBRARY_PATH="$deps/lib/$multi:$VULKAN_LIB_PATH${LIBRARY_PATH:+:$LIBRARY_PATH}"
export PKG_CONFIG_PATH="$deps/lib/$multi/pkgconfig:$deps/share/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
export PATH="$deps/bin:$PATH"
if [[ -f "$deps/bin/bison" ]]; then export BISON_PKGDATADIR="$deps/share/bison"; fi
export M4="$(command -v m4)"
export NO_GL=0 WORKSPACE="$src" DISPLAY_PROTOCOL=XCB
export PRODUCT_VERSION_MAJOR=5 PRODUCT_VERSION_MINOR=1 PRODUCT_VERSION_PATCH=5
export PRODUCT_ID=gfxbench_vulkan PRODUCT_NAME=GFXBench PRODUCT_VERSION=5.1.5
printf 'export AZTEC_PACKAGE=%q\n' "$pkg" > "$build/runtime"
if [[ "$deps" != /usr ]]; then
    printf 'export LD_LIBRARY_PATH=%q:${LD_LIBRARY_PATH:-}\n' "$deps/lib/$multi" >> "$build/runtime"
fi
source "$build/runtime"

# The Debian Poco headers use C++14 literals. Select C++17 for their consumers
# and provide the ThreadPool include previously imported by older Poco headers.
echo 'add_compile_options("$<$<COMPILE_LANGUAGE:CXX>:-std=c++17>")' > "$build/modern.cmake"
echo 'add_compile_options(-std=c++17 -include Poco/ThreadPool.h)' > "$build/modern-host.cmake"
opts=(
    -GNinja -DCMAKE_INSTALL_PREFIX="$build/install"
    -DCMAKE_MODULE_PATH="$src/frameworks/cmake-utils/cmake"
    -DCMAKE_PREFIX_PATH="$build/install;$deps;$sdk"
    -DCMAKE_BUILD_TYPE=Release '-DCMAKE_CXX_FLAGS_RELEASE=-O0 -DNDEBUG' '-DCMAKE_C_FLAGS_RELEASE=-O0 -DNDEBUG'
    -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DBUILD_SHARED_LIBS=OFF
    -DPNG_INCLUDE_DIRS="$deps/include" -DPNG_LIBRARIES=png16
)
cmake -S "$src/frameworks/ngrtl" -B "$build/ngrtl" "${opts[@]}" '-DNGRTL_MODULES=core;pngio'
cmake --build "$build/ngrtl" -j "${JOBS:-4}" --target install
cmake -S "$src/frameworks/testfw" -B "$build/testfw" "${opts[@]}" \
    -DPRODUCT_VERSION=5.1.5 -DPRODUCT_NAME=GFXBench -DPRODUCT_ID=gfxbench_vulkan \
    -DAPPLICATION_TYPE=developer -DBUNDLE_DATA=OFF -DTFW_PACKAGE_DIR="$pkg" \
    -DPLATFORM=linux -DDISPLAY_PROTOCOL=XCB -DRENDER_API=VULKAN -DDISABLE_GFX4=ON \
    -DTEST_MODULE=scene5 -DOPT_FIXUP_BUNDLE=OFF -DOPT_COMMUNITY_BUILD=OFF \
    -DWITH_OVR_SDK=0 -DEDITOR=OFF -DSILENCE_PLUGIN_LOAD_WARNINGS=1 \
    -DCMAKE_DISABLE_FIND_PACKAGE_epoxy=YES -DCMAKE_DISABLE_FIND_PACKAGE_glfw3=YES \
    -DCMAKE_DISABLE_FIND_PACKAGE_glfw=YES -DCMAKE_DISABLE_FIND_PACKAGE_GLEW=YES \
    -DPOCO_INCLUDE_DIRS="$deps/include" '-DPOCO_LIBRARIES=PocoUtil;PocoJSON;PocoXML;PocoFoundation;EGL;GLESv2' \
    -DCMAKE_PROJECT_tfw_deviceinfo_INCLUDE="$build/modern.cmake" \
    -DCMAKE_PROJECT_testfw_app_INCLUDE="$build/modern-host.cmake" \
    -DCMAKE_PROJECT_gfxb_common_INCLUDE="$build/modern.cmake" \
    -DCMAKE_PROJECT_gfxb_5_INCLUDE="$build/modern.cmake" \
    -DBENCHMARK_DIR="$src/gfxbench"
cmake --build "$build/testfw" -j "${JOBS:-4}" --target testfw_app
mkdir -p "$pkg/bin" "$pkg/plugins"
install -m 755 "$build/testfw/tfw-dev/testfw_app" "$pkg/bin/testfw_app"
python3 "$here/config.py" "$pkg" --deploy "$src"
