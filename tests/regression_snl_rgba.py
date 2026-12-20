#!/usr/bin/env python3
"""Run in the virtual environment from tests/record_snl.sh.

Usage: python tests/regression_snl_rgba.py REFERENCE_DIR PVR_ROOT NEW_OUTPUT_DIR

Reuse only the built source and staging-buffer observer. This renders two fresh
native references, records a fresh PVR base and checks both source-assisted
directions. SNL renders offscreen. Compare all four bytes in GPU readback order
before the benchmark drops alpha and vertically flips its PNG.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

from PIL import Image

from bitexact import ROOT, SIZE, difference, digest, fingerprint, image


def report(out):
    controls = {}
    for name in ('direct29', 'direct2925', 'pvr-live', 'pvr-observed', 'pvr-ref', 'mtk-play',
                 'mtk-record', 'pvr-play'):
        raw = image(out / f'{name}.rgba')
        if name in ('direct29', 'direct2925', 'pvr-live', 'mtk-play'):
            # Verify the staging buffer selection with the application's own
            # PNG where available. All comparisons below still use raw RGBA.
            png = out / ('mtk.png' if name == 'mtk-play' else f'{name}/frame_000.png')
            with Image.open(png) as frame:
                check = Image.frombytes('RGBA', SIZE, raw).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                if frame.size != SIZE or frame.convert('RGB').tobytes() != check.convert('RGB').tobytes():
                    raise ValueError(f'{name} staging buffer does not match benchmark RGB')
        controls[name] = raw
    with Image.open(out / 'pvr-base/frame_000.png') as frame:
        check = Image.frombytes('RGBA', SIZE, controls['direct29']).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if frame.size != SIZE or frame.convert('RGB').tobytes() != check.convert('RGB').tobytes():
            raise ValueError('the clean PVR recording changed benchmark RGB')
    if controls['direct29'] == controls['direct2925']:
        raise ValueError('native controls at distinct times unexpectedly match')
    rows = []
    for expected, actual in (
            ('direct29', 'pvr-live'), ('pvr-live', 'pvr-observed'),
            ('pvr-observed', 'pvr-ref'), ('direct29', 'pvr-ref'),
            ('direct29', 'mtk-play'), ('pvr-ref', 'mtk-play'),
            ('direct2925', 'mtk-record'), ('direct2925', 'pvr-play'),
            ('mtk-record', 'pvr-play')):
        a, b = controls[expected], controls[actual]
        rows.append(dict(expected=expected, actual=actual, passed=a == b,
                         differences=difference(a, b)))
    result = dict(case='SNL Aster Basin v3.1', mode='source-assisted',
                  format='RGBA8', width=SIZE[0], height=SIZE[1],
                  readback='GPU staging buffer at vkQueueWaitIdle, original row order',
                  pvr_preserve_alpha=True,
                  pvr_live_control=dict(trace_sha256=fingerprint(out / 'pvr-observed.pvrcbn'),
                                        note='Separate PVR capture with an extra readback layer'),
                  native_time_difference=difference(controls['direct29'], controls['direct2925']),
                  pvr_to_mtk=dict(trace_time_s=29, host_time_s=29.25,
                                  trace_sha256=fingerprint(out / 'ref.pvrcbn')),
                  mtk_to_pvr=dict(trace_time_s=29.25, base_time_s=29,
                                  trace_sha256=fingerprint(out / 'mtk.pvrcbn')),
                  images={name: dict(sha256=digest(raw), alpha_min=min(raw[3::4]),
                                     alpha_max=max(raw[3::4])) for name, raw in controls.items()},
                  comparisons=rows, passed=all(r['passed'] for r in rows))
    text = json.dumps(result, indent=2)
    print(text)
    (out / 'report.json').write_text(text + '\n')
    return int(not result['passed'])


def exercise(ref, pvr, out):
    out.mkdir()
    source = ref / 'SNL-Aster-Basin-V1-V5-Source/v31vk'
    observer = ref / 'observer'
    base, mtk = out / 'ref.pvrcbn', out / 'mtk.pvrcbn'
    env = {k: v for k, v in os.environ.items() if not k.startswith((
        'VK_INSTANCE_LAYERS', 'VK_LAYER_', 'VK_ADD_LAYER_', 'PVRCARBON_', 'MTK_', 'SNL_'))}
    env.update(BACKEND='system', LP_NUM_THREADS='2', OMP_NUM_THREADS='1',
               OPENBLAS_NUM_THREADS='1', MTK_CHECK_SIZE=str(4 * SIZE[0] * SIZE[1]),
               VK_INSTANCE_LAYERS='VK_LAYER_MTKCarbon_check', VK_LAYER_PATH=str(observer),
               PATH=str(Path(sys.executable).parent) + os.pathsep + env['PATH'])

    def run(name, *cmd, observe=True, **settings):
        log = out / f'{name}.log'
        if observe:
            settings['MTK_CHECK_RAW'] = out / f'{name}.rgba'
        with log.open('wb') as f:
            subprocess.run(cmd, cwd=out, env={**env, **{k: str(v) for k, v in settings.items()}},
                           stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                           check=True, timeout=240)
        text = log.read_text(errors='replace')
        if 'PVRCarbon|ERROR:' in text:
            raise ValueError(f'PVRCarbon error, see {log}')
        if observe:
            image(settings['MTK_CHECK_RAW'])
        return text

    def render(name, stamp, **settings):
        run(name, 'bash', source / 'run.sh', '--width', '160', '--save', '--times', stamp,
            '--out', out / name, **settings)

    def play(name, path):
        text = run(name, pvr / 'Player/Linux_x86_64/PVRCarbonPlayer', '--offscreen',
                   '--preserve-alpha', '--frame-delimiters=vkQueueWaitIdle', path)
        if 'File loading has finished (0 errors' not in text or 'PVRCarbon|Finished' not in text:
            raise ValueError(f'incomplete PVR playback, see {name}.log')

    render('direct29', '29')
    render('direct2925', '29.25')
    # An additional layer changes the layer list in the initial PVR record.
    # Keep the instrumented control separate from the supported clean ABI.
    observed = out / 'pvr-observed.pvrcbn'
    recorder = dict(PVRCARBON_compress_bundle='zstd', PVRCARBON_frame_grab_enable='false',
                    PVRCARBON_frame_delimiters='vkQueueWaitIdle', PVRCARBON_memory_tracking_mode='compare')
    render('pvr-live', '29', PVRCARBON_filename=observed, **recorder,
           VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon:VK_LAYER_MTKCarbon_check',
           VK_LAYER_PATH=f'{pvr}/Recorder/Vk/Linux_x86_64:{observer}')
    play('pvr-observed', observed)
    render('pvr-base', '29', observe=False, PVRCARBON_filename=base, **recorder,
           VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon', VK_LAYER_PATH=pvr / 'Recorder/Vk/Linux_x86_64')
    play('pvr-ref', base)

    # snl sets the Vulkan layer variables for its child. Add the observer below
    # that layer in the child only, without altering the benchmark or recorder.
    wrapper = out / 'observe-python'
    wrapper.write_text('''#!/bin/sh
set -eu
export VK_INSTANCE_LAYERS="$VK_INSTANCE_LAYERS:VK_LAYER_MTKCarbon_check"
export VK_LAYER_PATH="$VK_LAYER_PATH:$TEST_OBSERVER"
exec "$TEST_PYTHON" "$@"
''')
    wrapper.chmod(0o700)
    for mode, target in (('play', out / 'mtk.png'), ('record', mtk)):
        run(f'mtk-{mode}', sys.executable, ROOT / 'MTKCarbon', 'snl', mode, base,
            '--source', source, '--python', wrapper, '--time', '29.25', '-o', target,
            TEST_PYTHON=sys.executable, TEST_OBSERVER=observer)
    play('pvr-play', mtk)
    return report(out)


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit(f'usage: {sys.argv[0]} REFERENCE_DIR PVR_ROOT NEW_OUTPUT_DIR')
    sys.exit(exercise(*(Path(arg).resolve() for arg in sys.argv[1:])))
