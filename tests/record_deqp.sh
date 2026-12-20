#!/usr/bin/env bash
# Reproduce Vulkan reference captures with PVRCarbon 2026 R2 on Linux x86_64.
# Tested with Mesa lavapipe and VK-GL-CTS c9056165c920332b4a208142a567b50b7fe3ed51.
# Point VK_DRIVER_FILES at lvp_icd.x86_64.json to force a software device.
# Run from the project directory with a fresh output directory.
#   tests/record_deqp.sh /opt/PVRCarbon /opt/deqp/deqp-vk captures
# Each case creates a .pvrcbn, .txt, .qpa and recorder, export and player logs.
# Keep the dEQP vulkan/draw shader resources beside deqp-vk. No display is needed.
set -Eeuo pipefail

if [[ $# -ne 3 ]]; then
    echo "Usage: $0 /path/to/PVRCarbon /path/to/deqp-vk NEW_OUTPUT_DIR" >&2
    exit 2
fi
pvr=$(realpath "$1")
deqp=$(realpath "$2")
layers="$pvr/Recorder/Vk/Linux_x86_64"
dump="$pvr/CLI/Linux_x86_64/PVRCarbonToTxt"
player="$pvr/Player/Linux_x86_64/PVRCarbonPlayer"
for file in "$deqp" "$dump" "$player" "$layers/VkLayer_PowerVR_carbon.json" \
            "$(dirname "$deqp")"/vulkan/draw/VertexFetch.{vert,frag}; do
    if [[ ! -f "$file" ]]; then
        echo "Missing file $file" >&2
        exit 1
    fi
done
mkdir -- "$3"
out=$(realpath "$3")
# deqp-vk loads its resources relative to its working directory.
cd "$(dirname "$deqp")"

capture() {
    local path="$out/$1" test="$2" check="$3"
    trap 'echo "Failed $test. See $path.*" >&2' ERR
    echo "$test"
    VK_INSTANCE_LAYERS=VK_LAYER_POWERVR_carbon VK_LAYER_PATH="$layers" \
    PVRCARBON_filename="$path.pvrcbn" PVRCARBON_compress_bundle=none \
    PVRCARBON_frame_grab_enable=false PVRCARBON_frame_delimiters=vkQueueWaitIdle \
        "$deqp" --deqp-case="$test" --deqp-log-filename="$path.qpa" > "$path.record.log" 2>&1
    # dEQP also exits with success when a filter matches zero cases.
    grep -qF '<Result StatusCode="Pass">' "$path.qpa"
    "$dump" --single-line -o="$path.txt" "$path.pvrcbn" > "$path.dump.log" 2>&1
    grep -F "$check" "$path.txt" > /dev/null
    "$player" --offscreen "$path.pvrcbn" > "$path.play.log" 2>&1
    grep -qF 'File loading has finished (0 errors' "$path.play.log"
    trap - ERR
}
api=dEQP-VK.api.fill_and_update_buffer
capture first "$api.suballocation.fill_buffer_first_one" 'dstOffset = 0, size = 4, data = 50462976'
capture second "$api.suballocation.fill_buffer_second_one" 'dstOffset = 4, size = 4, data = 50462976'
capture update "$api.suballocation.update_buffer_whole" 'dataSize = 256, pData -> 00010203'
capture offset "$api.suballocation_bind_offset.fill_buffer_second_one" 'dstOffset = 4, size = 4, data = 50462976'
capture dedicated "$api.dedicated_alloc.fill_buffer_whole" 'dstOffset = 0, size = 256, data = 50462976'
capture whole "$api.suballocation.fill_buffer_vk_whole_size_1_extra_bytes_offset_4" \
    'dstOffset = 4, size = VK_WHOLE_SIZE, data = 16843009'
capture triangle dEQP-VK.draw.renderpass.simple_draw.simple_draw_triangle_list \
    'vertexCount = 6, instanceCount = 1, firstVertex = 2, firstInstance = 0'
capture copy dEQP-VK.compute.pipeline.basic.copy_ssbo_single_invocation \
    'groupCountX = 1, groupCountY = 1, groupCountZ = 1'
echo "8 dEQP captures passed, exported and replayed in $out"
