#!/usr/bin/env bash
# Locally extract the matching RenderDoc and Python ABI from Debian 12 amd64.
# Source PREFIX/env.sh in the Vulkan test shell. No system installation.
set -euo pipefail
if [[ $# != 1 || $(uname -m) != x86_64 ]]; then
    echo "Usage on Linux x86_64: bash tests/rdc/acquire.sh NEW_PREFIX" >&2
    exit 2
fi
mkdir "$1"
cd "$1"
mkdir packages
while read -r checksum poolpath; do
    path="packages/${poolpath##*/}"
    curl --fail --show-error --silent --location --retry 3 \
        "https://deb.debian.org/debian/pool/main/$poolpath" -o "$path"
    echo "$checksum  $path" | sha256sum --check -
    dpkg-deb --extract "$path" .
done <<'PACKAGES'
f3beaa03994ffedacf73c43a0843d53b062d347115d8af65bee2034552a4e6f9 p/python3.11/libpython3.11-minimal_3.11.2-6+deb12u8_amd64.deb
890b3540dad8a1ccc0deeca025db735bcc82629a76adacbe3b50fcc06ed528ca p/python3.11/libpython3.11-stdlib_3.11.2-6+deb12u8_amd64.deb
7abf7f2c381f9df1ead848665548117ec78a7cc23b7f25216986781da581d3b6 r/renderdoc/librenderdoc-dev_1.24+dfsg-1+deb12u1_amd64.deb
f3784061fd747e308e9e4ca1ff3450dbc7c69b6a2d4f1aefc42d0fbb82e834b5 r/renderdoc/librenderdoc_1.24+dfsg-1+deb12u1_amd64.deb
72de4b6b991e64ee86f09229f60c3f576f57800f1354154b2a43bb7fcd9d8696 libs/libstb/libstb0_0.0~git20220908.8b5f1f3+ds-1_amd64.deb
9f58a00406ea75eb3acac56e948aa8d80255651f59adf5aa3497e1f9ad0d4e78 r/renderdoc/python3-renderdoc_1.24+dfsg-1+deb12u1_amd64.deb
4aba533f7cc5e7b93b7ff24482840e96813f5bcde9cce028395b65a0d799ccee p/python3.11/python3.11-minimal_3.11.2-6+deb12u8_amd64.deb
dff2a695b8b579d659216d3949d2661cee62e4e6512feace775fcda9baab104d r/renderdoc/renderdoccmd_1.24+dfsg-1+deb12u1_amd64.deb
PACKAGES
# The Debian manifest uses an absolute path. Point only this private copy
# at the extracted library and enable discovery through XDG_DATA_DIRS.
python3 - <<'PY'
import json
from pathlib import Path
p = Path("usr/share/vulkan/implicit_layer.d/renderdoc_capture.json")
data = json.loads(p.read_text())
data["layer"]["library_path"] = str(Path("usr/lib/librenderdoc.so").resolve(strict=True))
p.write_text(json.dumps(data, indent=2) + "\n")
PY
cat > env.sh <<'ENV'
export RDCROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/usr"
export PATH="$RDCROOT/bin:$PATH"
export PYTHONPATH="$RDCROOT/lib/python3/dist-packages${PYTHONPATH:+:$PYTHONPATH}"
export LD_LIBRARY_PATH="$RDCROOT/lib:$RDCROOT/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export XDG_DATA_DIRS="$RDCROOT/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
ENV
source ./env.sh
python3.11 -c 'import renderdoc as rd; print("RenderDoc", rd.GetVersionString())'
