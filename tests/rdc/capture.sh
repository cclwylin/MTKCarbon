#!/usr/bin/env bash
# Capture all six frames, then compare every draw prefix and present against
# the same application with the draw range selected directly in its source.
set -euo pipefail
if [[ $# != 2 ]]; then
    echo "Usage: bash tests/rdc/capture.sh /path/to/scene NEW_OUTPUT_DIR" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
scene=$(realpath -e "$1")
mkdir "$2"
out=$(cd "$2" && pwd)
observer=$(realpath -e "$here/../rgba")
if [[ ! -f "$observer/librgba.so" ]]; then
    echo "Build the native observer with make -C tests/rgba" >&2
    exit 1
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
"${CC:-cc}" -O2 -fPIC -shared -I"${RDCROOT:-/usr}/include" "$here/trigger.c" -o "$tmp/trigger.so" -ldl
unset VK_LAYER_PATH VK_ADD_LAYER_PATH VK_INSTANCE_LAYERS ENABLE_VULKAN_RENDERDOC_CAPTURE
for i in 0 1 2 3; do
    VK_LAYER_PATH="$observer" VK_INSTANCE_LAYERS=VK_LAYER_MTK_rgba \
        MTK_RGBA="$out/control0$i.rgba" MTK_RGBA_FRAMES=6 "$scene" 0 "$i"
done
LD_PRELOAD="$tmp/trigger.so" renderdoccmd capture -w -c "$out/all" "$scene"
python3.11 "$here/reference.py" --output "$out" --native-dir "$out" "$out"/all_frame{0..5}.rdc
