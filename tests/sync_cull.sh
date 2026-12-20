#!/usr/bin/env bash
# Build one additional binary, leaving the original suite and all assets untouched.
# Usage: bash tests/sync_cull.sh ORIGINAL_SUITE NEW_WORK_DIRECTORY
set -euo pipefail
[[ $# == 2 ]] || { echo "Expected ORIGINAL_SUITE NEW_WORK_DIRECTORY" >&2; exit 2; }
suite=$(realpath "$1")
mkdir -- "$2"
work=$(realpath "$2")
here=$(cd "$(dirname "$0")" && pwd)
cp -a "$suite/src" "$work/src"
ln -s "$suite/assets" "$work/assets"
cd "$work"
python3 - <<'PY'
from pathlib import Path
import difflib
path = Path('src/examples/computecullandlod/computecullandlod.cpp')
before = path.read_text()
update = '\t\t\tupdateUniformBuffer();\n'
wait = '\t\t\tVK_CHECK_RESULT(vkWaitForFences(device, 1, &waitFences[currentBuffer], VK_TRUE, UINT64_MAX));\n'
reset = '\t\t\tVK_CHECK_RESULT(vkResetFences(device, 1, &compute.fences[currentBuffer]));\n'
if any(before.count(seq) != 1 for seq in [update, wait, reset]):
    raise ValueError("expected pinned Sascha source")
# Wait until neither GPU pass can still read this frame's uniform buffer,
# then publish the new matrices before either queue submission.
after = before.replace(wait, '').replace(update, '').replace(reset, reset + wait + update)
path.write_text(after)
diff = difflib.unified_diff(before.splitlines(True), after.splitlines(True), 'a/'+str(path), 'b/'+str(path))
Path('computecullandlod.patch').write_text(''.join(diff))
PY
cmake -S src -B build -G Ninja -DUSE_HEADLESS=ON -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_FLAGS_RELEASE='-O0 -DNDEBUG' -DCMAKE_C_FLAGS_RELEASE='-O0 -DNDEBUG'
ninja -C build -j "${JOBS:-3}" computecullandlod
mkdir bin
while read -r name; do
    if [[ $name == computecullandlod ]]; then
        ln -s "$work/build/bin/$name" "bin/$name"
    else
        ln -s "$suite/build/bin/$name" "bin/$name"
    fi
done < "$here/sascha90.txt"
echo "Synchronized variant ready in $work/bin"
