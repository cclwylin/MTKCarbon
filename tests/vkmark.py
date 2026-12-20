#!/usr/bin/env python3
"""Check all 13 vkmark defaults plus a translucent clear, one frame each.

Build MTKCarbon and tests/rgba first. Use the vkmark tree and Meson build
from tests/headless-workloads.sh (vkmark 83a128d). With PVR set, run
    python3 tests/vkmark.py /path/to/headless-workloads /new/result-directory

Only the test's private headless plugin changes. It requests readable
five-image swapchains for tests/rgba and the full replay profile. Scene
sources, shaders, models, main executable and original plugin stay untouched.
"""
import argparse
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys

from bitexact import ROOT, difference, digest, image, oracle, run

ALPHA = 'clear:color=0.25,0.5,0.75,0.25'
RGBA = ROOT / 'tests/rgba'
MTK = ROOT / 'MTKCarbon'


def headless(args):
    src = args.build / 'vkmark/src'
    ws = src / 'ws'
    code = (ws / 'swapchain_window_system.cpp').read_text()
    for old, new in [
        ('surface_caps.minImageCount, 3u', 'surface_caps.minImageCount, 5u'),
        ('vk::ImageUsageFlagBits::eTransferDst)',
         'vk::ImageUsageFlagBits::eTransferDst | vk::ImageUsageFlagBits::eTransferSrc)'),
    ]:
        if code.count(old) != 1:
            raise ValueError('expected pinned vkmark 83a128d swapchain source')
        code = code.replace(old, new)
    plugin = args.output / 'headless'
    plugin.mkdir()
    adapted = plugin / 'swapchain_window_system.cpp'
    adapted.write_text(code)
    run(args, args.output, 'compile', [
        os.environ.get('CXX', 'c++'), '-std=c++17', '-shared', '-fPIC',
        '-I', src, '-I', ws, '-I', args.build / 'build/src',
        adapted, ws / 'headless_native_system.cpp', ws / 'headless_window_system_plugin.cpp',
        '-lvulkan', '-o', plugin / 'headless.so'])
    return plugin


def check(args, scene, work, plugin):
    app = [args.build / 'build/src/vkmark', '--winsys', 'headless',
           '--winsys-dir', plugin, '--data-dir', args.build / 'vkmark/data',
           '-s', '160x90', '-b', scene + ':duration=0']
    native = work / 'native.rgba'
    log = run(args, work, 'native', app, VK_INSTANCE_LAYERS='VK_LAYER_MTK_rgba',
              VK_LAYER_PATH=RGBA, MTK_RGBA=native)
    if '[' + scene.split(':')[0] + ']' not in log or ' FPS:' not in log:
        raise ValueError('vkmark did not complete the requested benchmark')
    pixels = image(native)
    colors = len(set(memoryview(pixels).cast('I')))
    if scene == ALPHA and pixels != bytes.fromhex('4080bf40') * (160 * 90):
        raise ValueError('incorrect fractional clear RGBA8 components')
    if scene != ALPHA and scene != 'clear' and colors < 2:
        raise ValueError('unexpected uniform image')
    row = {'native_sha256': digest(pixels), 'unique_colors': colors}
    for recorder in ('pvr', 'mtk'):
        d = work / recorder
        d.mkdir()
        trace = d / 'capture.pvrcbn'
        live = d / 'live.rgba'
        if recorder == 'pvr':
            run(args, d, 'record', app, MTK_RGBA=live,
                VK_LAYER_PATH=os.pathsep.join([str(args.pvr / 'Recorder/Vk/Linux_x86_64'), str(RGBA)]),
                VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon:VK_LAYER_MTK_rgba',
                PVRCARBON_filename=trace, PVRCARBON_frame_grab_enable='false',
                PVRCARBON_memory_tracking_mode='compare', PVRCARBON_compress_bundle='none')
        else:
            run(args, d, 'record', [MTK, 'record', '--profile', 'full', '--rgba',
                                     live, '-o', trace, '--', *app])
        vendor = oracle(args, d, trace)
        output = d / 'replay.rgba'
        run(args, d, 'replay', [MTK, 'play', '--profile', 'full', '-o', output, trace])
        for player, frame in [('live', image(live)), ('pvr', vendor), ('mtk', image(output))]:
            row[f'{recorder}_{player}'] = difference(pixels, frame)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('build', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--pvr', type=Path, default=os.getenv('PVR'), required='PVR' not in os.environ)
    p.add_argument('--timeout', type=int, default=120)
    args = p.parse_args()
    for key in ('build', 'output', 'pvr'):
        setattr(args, key, getattr(args, key).resolve())
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    args.output.mkdir(parents=True)
    defaults = (args.build / 'vkmark/src/default_benchmarks.cpp').read_text()
    scenes = re.findall(r'^\s*"([^"]+)"[,]?$', defaults, re.M)
    if len(set(scenes)) != 13:
        p.error('expected the pinned 13 default vkmark benchmarks')
    plugin = headless(args)
    rows = {}
    for index, scene in enumerate(scenes + [ALPHA]):
        d = args.output / f'{index:02d}-{scene.split(":")[0]}'
        d.mkdir()
        try:
            row = check(args, scene, d, plugin)
            ok = all(item['bits'] == 0 for item in row.values() if isinstance(item, dict))
            row['status'] = 'match' if ok else 'mismatch'
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            row = {'status': 'error', 'error': str(exc)}
        rows[scene] = row
        print(scene, row['status'], row.get('error', ''), flush=True)
    count = sum(item['status'] == 'match' for item in rows.values())
    report = {
        'vkmark': '83a128d65b1adddfacb4fa2e555a7e90817a7266',
        'fixture': 'Private headless plugin requests 5 images and TRANSFER_SRC. Duration 0.',
        'comparison': 'First presented 160x90 RGBA8 vs direct vkmark. Keys are recorder_player. '
                      'Both live captures and both players checked for each recorder. '
                      'PVRCarbonPlayer uses --preserve-alpha. MTKCarbon uses full.',
        'matched': count, 'tested': len(rows), 'results': rows,
    }
    (args.output / 'vkmark.json').write_text(json.dumps(report, indent=2) + '\n')
    return int(count != len(rows))


if __name__ == '__main__':
    sys.exit(main())
