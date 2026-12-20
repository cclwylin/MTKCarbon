#!/usr/bin/env bash
# Usage: PVR=/opt/PVRCarbon bash tests/sascha90.sh /absolute/suite/build/bin NEW_OUTPUT [--align-buffers]
set -euo pipefail
[[ ( $# == 2 || ( $# == 3 && ${3:-} == --align-buffers ) ) && -n ${PVR:-} ]] || {
    echo "Set PVR and specify BIN NEW_OUTPUT [--align-buffers]" >&2
    exit 2
}
bin=$(realpath "$1")
export PVR=$(realpath "$PVR")
mkdir -- "$2"
out=$(realpath "$2")
cd "$(dirname "$0")/.."
if [[ -f "$bin/../computecullandlod.patch" ]]; then
    cp "$bin/../computecullandlod.patch" "$out/"
fi
make -j"${JOBS:-3}"
python3 tests/regression_render.py "$bin" "$out/renderheadless"
python3 tests/record_rgba.py "$bin" "$out/recordings" --jobs 2
status=0
for stage in reference play record summary; do
    extra=()
    if [[ "$stage" == record && $# == 3 ]]; then extra+=("$3"); fi
    python3 tests/bitexact.py "$stage" "$bin" "$out/recordings" "$out/exact" --jobs "${JOBS:-3}" "${extra[@]}" || status=1
done
if python3 tests/summary90.py "$out"; then
    python3 tests/sascha_sizes.py "$out" | tee "$out/sascha90-sizes.json" || status=1
else
    status=1
fi
python3 tests/gallery.py "$out/exact" "$out/renderheadless" "$out/gallery.html" --recordings "$out/recordings" || status=1
exit "$status"
