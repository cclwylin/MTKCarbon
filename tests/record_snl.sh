#!/usr/bin/env bash
# Reproduce a single offscreen Aster Basin V3.1 frame and two independent references.
# Usage: SNL_SHA256=<trusted archive checksum> tests/record_snl.sh SNL-Aster-Basin-V1-V5-Source.zip /opt/PVRCarbon NEW_DIRECTORY
# Tested with PVRCarbon 2026 R2, Python 3.12, g++ 14 and Mesa 25.0.7 on Debian 13 amd64.
# System requirements: unzip, g++, libvulkan-dev, mesa-vulkan-drivers, glslang-tools,
# spirv-tools and a Python 3.12 installation with venv/pip. Network needed for PyPI
# and the source archive's SHA-256 checked Poly Haven CC0 textures. Allow 2 GiB disk.
# Set VK_DRIVER_FILES to the lavapipe ICD manifest for reproducible software rendering.
# This script uses an explicit layer only for the specified process. No graphics window.
set -euo pipefail
[[ $# == 3 ]] || { echo "Usage: $0 SOURCE_ZIP PVR_ROOT NEW_DIRECTORY" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
zip=$(realpath "$1")
pvr=$(realpath "$2")
[[ ${SNL_SHA256:-} =~ ^[[:xdigit:]]{64}$ ]] || { echo "Set SNL_SHA256 to the trusted source ZIP digest." >&2; exit 2; }
echo "$SNL_SHA256  $zip" | sha256sum -c -
command -v glslangValidator
test -x "$pvr/Player/Linux_x86_64/PVRCarbonPlayer"
test -x "$pvr/CLI/Linux_x86_64/PVRCarbonToTxt"
mkdir -- "$3"
cd "$3"
mkdir tmp observer
export TMPDIR="$PWD/tmp" BACKEND=system
unset VK_INSTANCE_LAYERS VK_LAYER_PATH
unzip -q "$zip"
src="$PWD/SNL-Aster-Basin-V1-V5-Source"
(cd "$src" && sha256sum -c SHA256SUMS.txt --quiet)
"${PYTHON:-python3}" -m venv .venv
source .venv/bin/activate
python -m pip install -r "$src/v31vk/requirements.txt"
python -m pip install "zstandard>=0.22"
python "$src/fetch-textures.py"
bash "$src/v31vk/build.sh"
cp "$here/aster_readback/check.json" observer/
g++ -std=c++17 -Wall -Wextra -Werror -fPIC -shared -Wl,-Bsymbolic \
    "$here/aster_readback/check.cpp" -o observer/libcheck.so

render() {
    bash "$src/v31vk/run.sh" --width 160 --save --times "$1" --out "$PWD/$2"
}
render 29 reference
render 29.25 reference2925
VK_INSTANCE_LAYERS=VK_LAYER_POWERVR_carbon VK_LAYER_PATH="$pvr/Recorder/Vk/Linux_x86_64" \
    PVRCARBON_filename="$PWD/snl.pvrcbn" PVRCARBON_compress_bundle=zstd \
    PVRCARBON_frame_grab_enable=false PVRCARBON_frame_delimiters=vkQueueWaitIdle \
    PVRCARBON_memory_tracking_mode=compare render 29 snl >snl.log 2>&1
cmp reference/frame_000.png snl/frame_000.png
"$pvr/CLI/Linux_x86_64/PVRCarbonToTxt" --single-line -o=snl.txt snl.pvrcbn >snl.dump.log 2>&1
test "$(grep -c ' vkCmdDraw(' snl.txt)" == 358
test "$(grep -c ' vkCmdDrawIndexed(' snl.txt)" == 6
test "$(grep -c ' vkCmdDrawIndirect(' snl.txt)" == 3
test "$(grep -c ' vkCmdDispatch(' snl.txt)" == 7
# No vkQueuePresentKHR: read the 160*90*4 staging buffer copied by readRGBA instead.
VK_LAYER_PATH="$PWD/observer" VK_INSTANCE_LAYERS=VK_LAYER_MTKCarbon_check \
    MTK_CHECK_RAW="$PWD/snl.bin" MTK_CHECK_SIZE=57600 \
    "$pvr/Player/Linux_x86_64/PVRCarbonPlayer" --offscreen --frame-delimiters=vkQueueWaitIdle \
    snl.pvrcbn >snl.check.log 2>&1
grep -q 'File loading has finished (0 errors' snl.check.log
python - <<'PY'
from PIL import Image
from pathlib import Path
from hashlib import sha256
raw = Path("snl.bin").read_bytes()
if len(raw) != 160 * 90 * 4:
    raise SystemExit("Invalid readback length")
frame = Image.frombytes("RGBA", (160, 90), raw).convert("RGB").transpose(Image.Transpose.FLIP_TOP_BOTTOM)
frame.save("playback.png")
a = frame.tobytes()
b = Image.open("reference/frame_000.png").convert("RGB").tobytes()
print("Reference RGB SHA256", sha256(b).hexdigest())
print("Replayed RGB SHA256", sha256(a).hexdigest())
if a != b:
    raise SystemExit("PVRCarbonPlayer and unrecorded renders differ")
PY
echo "Reference captures passed in $PWD"
