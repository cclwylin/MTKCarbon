#!/usr/bin/env python3
"""Both directions for the source-assisted Aster Basin profile.
Input folder is produced by tests/record_snl.sh. Use that virtual environment.
"""
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def main():
    if len(sys.argv) != 4:
        sys.exit(f'usage: {sys.argv[0]} REFERENCE_DIR PVR_ROOT NEW_OUTPUT_DIR')
    ref, pvr, out = (Path(x).resolve() for x in sys.argv[1:])
    out.mkdir()
    source = ref/'SNL-Aster-Basin-V1-V5-Source/v31vk'
    base = ref/'snl.pvrcbn'
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('VK_LAYER_', 'VK_INSTANCE_LAYERS', 'PVRCARBON_', 'SNL_'))}
    def run(name, *cmd, **variables):
        with (out/f'{name}.log').open('wb') as log:
            subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                           env={**env, **{k: str(v) for k,v in variables.items()}}, check=True)
    def mtk(mode, dest):
        run(mode, sys.executable, ROOT/'MTKCarbon', 'snl', mode, base,
            '--source', source, '--time', '29.25', '-o', dest)

    # The scene host is deliberately at t=29.25 while the reference trace is t=29.
    mtk('play', out/'mtk.png')
    mtk('record', out/'mtk.pvrcbn')
    run('pvr', pvr/'Player/Linux_x86_64/PVRCarbonPlayer', '--offscreen',
        '--frame-delimiters=vkQueueWaitIdle', out/'mtk.pvrcbn',
        VK_LAYER_PATH=ref/'observer', VK_INSTANCE_LAYERS='VK_LAYER_MTKCarbon_check',
        MTK_CHECK_RAW=out/'readback.bin', MTK_CHECK_SIZE=57600)
    if 'File loading has finished (0 errors' not in (out/'pvr.log').read_text():
        raise RuntimeError('PVRCarbonPlayer reported an error')
    raw = (out/'readback.bin').read_bytes()
    if len(raw) != 57600:
        raise RuntimeError('invalid SNL readback length')
    Image.frombytes('RGBA', (160, 90), raw).convert('RGB').transpose(
        Image.Transpose.FLIP_TOP_BOTTOM).save(out/'pvr.png')

    def rgb(path):
        with Image.open(path) as im:
            if im.size != (160, 90):
                raise ValueError('unexpected frame dimensions')
            return im.convert('RGB').tobytes()
    a, b = (rgb(ref/d/'frame_000.png') for d in ('reference', 'reference2925'))
    if a == b:
        raise RuntimeError('the two independent references must differ')
    rows = []
    for direction, t, expected, name in (
            ('PVRCarbon_to_MTKCarbon', 29, a, 'mtk.png'),
            ('MTKCarbon_to_PVRCarbon', 29.25, b, 'pvr.png')):
        actual = rgb(out/name)
        rows.append(dict(case='SNL Aster Basin v3.1', mode='source-assisted',
                         direction=direction, time_s=t, passed=actual == expected,
                         rgb_differences=sum(x != y for x,y in zip(actual, expected)),
                         expected_sha256=sha256(expected).hexdigest(),
                         actual_sha256=sha256(actual).hexdigest()))
    result = json.dumps(rows, indent=2)
    print(result)
    (out/'report.json').write_text(result+'\n')
    return int(not all(r['passed'] for r in rows))


if __name__ == '__main__':
    sys.exit(main())
