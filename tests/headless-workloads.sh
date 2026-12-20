#!/usr/bin/env bash
# Usage: bash headless-workloads.sh /path/to/empty-workdir
# Linux x86_64. Requires gcc 14 (C++20), Meson, Ninja, pkg-config, curl,
# Vulkan headers/loader + vk.xml, a driver with VK_EXT_headless_surface,
# GLM and libassimp-dev. PVR is the optional PVRCarbon install root.
set -euo pipefail
mkdir -p "${1:?Specify an empty directory for builds and results}"
cd "$1"
if [[ -n "$(ls -A)" ]]; then
  echo "Work directory must be empty" >&2
  exit 1
fi
fetch_source() {
  local name="$1" repo="$2" rev="$3" hash="$4"
  curl -fsSL --retry 2 "https://codeload.github.com/$repo/tar.gz/$rev" -o "$name.tar.gz"
  echo "$hash  $name.tar.gz" | sha256sum --check
  mkdir "$name"
  tar -xzf "$name.tar.gz" --strip-components=1 -C "$name"
}
fetch_source sascha SaschaWillems/Vulkan 4415c09b08f3042d12c018944cc6641e1cca07d3 5268c67d6073e7ff7f51dae7892fc60e510585326b3beaf5657f4d3fb1c4e045
fetch_source vkmark vkmark/vkmark 83a128d65b1adddfacb4fa2e555a7e90817a7266 353a105d7dc00fc1555db519099c72037caedbcde842a3959d34453d268f9d5d
g++ -std=c++20 -DNDEBUG -DVK_EXAMPLE_SHADERS_DIR="\"$PWD/sascha/shaders/\"" \
    -I sascha/base -I sascha/external -c sascha/base/VulkanTools.cpp -o tools.o
for name in computeheadless renderheadless; do
  g++ -std=c++20 -DNDEBUG -I sascha/base -I sascha/external \
      "sascha/examples/$name/$name.cpp" tools.o -lvulkan -o "$name"
done
meson setup build vkmark -Dxcb=false -Dwayland=false -Dkms=false -Ddebug=false
ninja -C build -j3 src/vkmark src/headless.so
export VKMARK_WINDOW_SYSTEM_DIR="$PWD/build/src" VKMARK_DATA_DIR="$PWD/vkmark/data"
benchmark=(./build/src/vkmark --winsys headless -s 160x90 -b clear:duration=0:color=0.25,0.5,0.75,1 -b cube:duration=0)
./computeheadless </dev/null
./renderheadless </dev/null
mv headless.ppm reference.ppm
"${benchmark[@]}"
if [[ -z "${PVR:-}" ]]; then exit 0; fi
record_trace() {
  local base="$1"
  shift
  VK_LAYER_PATH="$PVR/Recorder/Vk/Linux_x86_64" VK_INSTANCE_LAYERS=VK_LAYER_POWERVR_carbon \
    PVRCARBON_filename="$PWD/$base.pvrcbn" PVRCARBON_compress_bundle=none \
    PVRCARBON_frame_grab_enable=false PVRCARBON_frame_delimiters="${delimiter:-vkQueueWaitIdle}" \
    "$@" </dev/null
  "$PVR/CLI/Linux_x86_64/PVRCarbonToTxt" --single-line "-o=$base.txt" "$base.pvrcbn"
}
record_trace compute ./computeheadless
# Avoid page-guard tracking when std::ofstream writes from mapped memory.
PVRCARBON_memory_tracking_mode=compare record_trace sascha_compare ./renderheadless
cmp reference.ppm headless.ppm
record_trace benchmark "${benchmark[@]}"
test "$(grep -c 'vkCmdDrawIndexed(.*indexCount = 3, instanceCount = 1' sascha_compare.txt)" = 3
test "$(grep -c 'vkCmdDispatch(.*groupCountX = 32, groupCountY = 1, groupCountZ = 1' compute.txt)" = 1
test "$(grep -c 'vkQueuePresentKHR(' benchmark.txt)" = 2
grep -q 'vkCmdDraw(.*vertexCount = 36, instanceCount = 1' benchmark.txt
grep -q 'vkCmdClearColorImage(.*0.250000F, 0.500000F, 0.750000F, 1.000000F' benchmark.txt
delimiter=vkQueuePresentKHR record_trace present "${benchmark[@]}"
player="$PVR/Player/Linux_x86_64/PVRCarbonPlayer"
for base in compute sascha_compare benchmark; do
  "$player" --offscreen "$base.pvrcbn"
done
"$player" --offscreen --capture-frames --capture-frames-filename-template=present_%frame present.pvrcbn
test -s present_0.png && test -s present_1.png
