#!/usr/bin/env python3
"""Verify 60 continuous frames of each default vkmark benchmark.

After tests/headless-workloads.sh has built vkmark with Meson and Ninja,
set PVR to the PowerVR Carbon root and run
    python3 tests/vkmark60.py /path/to/headless-workloads /new/results

The private test build advances vkmark's clock by 1/60 s after each present.
All three processes render one simulated second with identical scene timing.
FPS values reflect that clock and cannot be used as performance measurements.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import resource
import shlex
import subprocess
import sys

from bitexact import difference, digest, image, run
from vkmark import MTK, RGBA, headless

N = 60
SIZE = 160 * 90 * 4
EXPECTED = set(range(N))
ERRORS = (ValueError, OSError, subprocess.SubprocessError)


def executable(args):
    """Relink the upstream scene objects with a deterministic test clock."""
    src = args.build / 'vkmark/src'
    build = args.build / 'build/src'
    loop = (src / 'main_loop.cpp').read_text()
    util = (src / 'util.cpp').read_text()
    if loop.count('scene.update();') != 1:
        raise ValueError('unexpected vkmark loop')
    loop = loop.replace('scene.update();', 'extern uint64_t test_frame; ++test_frame; scene.update();')
    util, replaced = re.subn(
        r'uint64_t Util::get_timestamp_us\(\)\n\{.*?\n\}',
        'uint64_t test_frame = 0;\nuint64_t Util::get_timestamp_us() { return test_frame * 1000000 / 60; }',
        util, flags=re.S)
    if replaced != 1:
        raise ValueError('unexpected vkmark clock')
    out = args.output
    (out / 'util.cpp').write_text(util)
    (out / 'main_loop.cpp').write_text(loop)
    libs = subprocess.check_output(['pkg-config', '--libs', 'assimp'], text=True)
    core = sorted(obj for obj in (build / 'libvkmark-core.a.p').glob('*.o')
                  if obj.name not in ('util.cpp.o', 'main_loop.cpp.o'))
    run(args, out, 'link', [
        os.environ.get('CXX', 'c++'), '-std=c++17', '-I', src, '-I', build,
        out / 'main_loop.cpp', out / 'util.cpp', *sorted((build / 'vkmark.p').glob('*.o')),
        *core, f'-Wl,--dynamic-list={src}/dynamic.list', '-lvulkan', '-ldl',
        *shlex.split(libs), '-o', out / 'vkmark'])
    return out / 'vkmark'


def raw(path):
    if path.stat().st_size != SIZE * N:
        raise ValueError(f'{path.name} requires {SIZE * N} bytes, got {path.stat().st_size}')
    return path.read_bytes()


def compare(reference, data):
    bad = {}
    for i in range(N):
        a, b = reference[i * SIZE:(i + 1) * SIZE], data[i * SIZE:(i + 1) * SIZE]
        if a != b:
            bad[i] = difference(a, b)
    return {'frames': N, 'matching': N - len(bad), 'mismatches': bad, 'sha256': digest(data)}


def play_pvr(args, work, trace):
    log = run(args, work, 'pvr', [
        args.pvr / 'Player/Linux_x86_64/PVRCarbonPlayer', '--offscreen', '--preserve-alpha',
        '--capture-frames=0-59', f'--capture-frames-path={work}',
        '--capture-frames-filename-template=pvr_%frame', trace])
    if 'File loading has finished (0 errors' not in log or 'PVRCarbon|Finished' not in log:
        raise ValueError('PowerVR player did not finish loading')
    ids = {int(path.stem.split('_')[1]) for path in work.glob('pvr_*.png')}
    if ids != EXPECTED:
        raise ValueError(f'PowerVR capture missing {sorted(EXPECTED - ids)}, extra {sorted(ids - EXPECTED)}')
    return b''.join(image(work / f'pvr_{i}.png') for i in range(N))


def play_mtk(args, work, trace):
    replay = work / 'replay.rgba'
    run(args, work, 'replay', [MTK, 'play', '--profile', 'full', '--frames', '60',
                               '-o', replay, trace])
    return raw(replay)


def check(args, app, spec):
    index, scene = spec
    folder = f'{index:02d}-{scene.split(":")[0]}'
    work = args.output / folder
    work.mkdir()
    command = [*app, '-b', scene + ':duration=1']
    native = work / 'native.rgba'
    row = {'directory': folder, 'comparisons': {}, 'errors': {}}
    try:
        log = run(args, work, 'native', command, VK_INSTANCE_LAYERS='VK_LAYER_MTK_rgba',
                  VK_LAYER_PATH=RGBA, MTK_RGBA=native, MTK_RGBA_FRAMES=N)
        if '[' + scene.split(':')[0] + ']' not in log or ' FPS: 60 ' not in log:
            raise ValueError('vkmark did not complete its simulated second')
        reference = raw(native)
        row['native_sha256'] = digest(reference)
        hashes = [digest(reference[i * SIZE:(i + 1) * SIZE]) for i in range(N)]
        (work / 'frames.json').write_text(json.dumps(hashes, indent=2) + '\n')
        row['distinct_frames'] = len(set(hashes))
        if scene != 'clear' and len(set(memoryview(reference[:SIZE]).cast('I'))) < 2:
            raise ValueError('unexpected blank scene')
    except ERRORS as exc:
        row['errors']['native'] = str(exc)
        row['status'] = 'error'
        return row

    for recorder in ('pvr', 'mtk'):
        d = work / recorder
        d.mkdir()
        trace, live = d / 'capture.pvrcbn', d / 'live.rgba'
        try:
            if recorder == 'pvr':
                run(args, d, 'record', command, MTK_RGBA=live, MTK_RGBA_FRAMES=N,
                    VK_LAYER_PATH=os.pathsep.join([str(args.pvr / 'Recorder/Vk/Linux_x86_64'), str(RGBA)]),
                    VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon:VK_LAYER_MTK_rgba',
                    PVRCARBON_filename=trace, PVRCARBON_frame_grab_enable='false',
                    PVRCARBON_memory_tracking_mode='compare', PVRCARBON_compress_bundle='none')
            else:
                run(args, d, 'record', [MTK, 'record', '--profile', 'full', '--frames', '60',
                                         '--rgba', live, '-o', trace, '--', *command])
        except ERRORS as exc:
            row['errors'][recorder + '_record'] = str(exc)
            continue
        for player, capture in (('live', lambda: raw(live)),
                                ('mtk', lambda: play_mtk(args, d, trace)),
                                ('pvr', lambda: play_pvr(args, d, trace))):
            key = f'{recorder}_{player}'
            try:
                row['comparisons'][key] = compare(reference, capture())
            except ERRORS as exc:
                row['errors'][key] = str(exc)
    row['status'] = 'error' if row['errors'] else (
        'match' if all(test['matching'] == N for test in row['comparisons'].values()) else 'mismatch')
    (work / 'result.json').write_text(json.dumps(row, indent=2) + '\n')
    print(scene, row['status'], row['distinct_frames'], 'distinct', row['errors'], flush=True)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('build', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--pvr', type=Path, default=os.getenv('PVR'), required='PVR' not in os.environ)
    p.add_argument('--timeout', type=int, default=240)
    p.add_argument('--jobs', type=int, choices=(1, 2), default=1)
    args = p.parse_args()
    for key in ('build', 'output', 'pvr'):
        setattr(args, key, getattr(args, key).resolve())
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    args.output.mkdir(parents=True)
    defaults = (args.build / 'vkmark/src/default_benchmarks.cpp').read_text()
    scenes = re.findall(r'^\s*"([^"]+)"[,]?$', defaults, re.M)
    if len(scenes) != 13 or len(set(scenes)) != 13:
        p.error('expected the pinned 13 default vkmark benchmarks')
    app = [executable(args), '--winsys', 'headless', '--winsys-dir', headless(args),
           '--data-dir', args.build / 'vkmark/data', '-s', '160x90']
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = dict(zip(scenes, pool.map(lambda spec: check(args, app, spec), enumerate(scenes)), strict=True))
    count = sum(item['status'] == 'match' for item in rows.values())
    report = {
        'vkmark': '83a128d65b1adddfacb4fa2e555a7e90817a7266',
        'fixture': 'Private headless plugin requests 5 images and TRANSFER_SRC. '
                   'One simulated second per process with a 60 Hz test clock. Unchanged scenes.',
        'comparison': '60 consecutive 160x90 RGBA8 frames vs direct vkmark. '
                      'Keys are recorder_player. Frame indices are zero-based. '
                      'PowerVR uses --preserve-alpha. MTKCarbon uses full --frames 60.',
        'matched': count, 'tested': len(rows), 'results': rows,
    }
    (args.output / 'vkmark60.json').write_text(json.dumps(report, indent=2) + '\n')
    return int(count != len(rows))


if __name__ == '__main__':
    sys.exit(main())
