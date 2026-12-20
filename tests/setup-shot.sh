#!/usr/bin/env bash
# Local user-only x86_64 package extraction for live first-present screenshots.
# Usage: tests/setup-shot.sh /path/to/layer
# Then, in a fresh working directory, with the desired Vulkan ICD selected:
#   /path/to/layer/layer.sh /path/to/bin/triangle -w 160 -h 90 -b -bw 0 -bfs 1
# Compare the resulting 0.ppm (RGB only) with the original player's frame 0.
set -euo pipefail
mkdir -p "${1:?Specify a local layer installation directory}"
cd "$1"
url='https://packages.lunarg.com/vulkan/pool/main/l/lunarg-tools/lunarg-vulkan-layers_1.4.313.0~rc2-1lunarg22.04-1_amd64.deb'
sha=dac3513ff37d1e2a57fb8ec98137de245a61abe04e8f159fa8aff9ef796a8b15
curl -fSsL --retry 2 "$url" -o layer.deb
echo "$sha  layer.deb" | sha256sum --check
dpkg-deb -x layer.deb .
cat > layer.sh <<'SH'
#!/usr/bin/env bash
set -eu
directory=$(dirname "$(realpath "$0")")
export VK_LAYER_PATH="$directory/usr/share/vulkan/explicit_layer.d"
export VK_INSTANCE_LAYERS=VK_LAYER_LUNARG_screenshot
export LD_LIBRARY_PATH="$directory/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export VK_SCREENSHOT_FRAMES=0
export VK_SCREENSHOT_DIR="$PWD"
export VK_SCREENSHOT_FORMAT=USE_SWAPCHAIN_COLORSPACE
exec "$@"
SH
chmod +x layer.sh
