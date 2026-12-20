#!/usr/bin/env python3
"""Cross-play one 1,000-frame recording per recorder of the adapted SimpleDraw case.

python3 tests/deqp1000/build.py /tmp/deqp1000
python3 tests/deqp1000/run.py /opt/PVRCarbon /tmp/deqp1000/deqp1000 /tmp/first-run

The directory must be new. Keep the raw RGBA files and transcripts there
for independent inspection. The compact result is deqp1000-adapted.json.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from build import REVISION


ROOT = Path(__file__).resolve().parents[2]
OBSERVER = ROOT / 'tests/aster_readback'
MTK = ROOT / 'MTKCarbon'
FRAMES = 1000
SIZE = 160 * 90 * 4
SOURCES = ('native', 'pvr_live', 'mtk_play', 'mtk_live', 'pvr_play')
DIRECTIONS = (('pvr_live', 'mtk_play'), ('mtk_live', 'pvr_play'))


def run(work, label, command, **settings):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('VK_INSTANCE_LAYERS', 'VK_LAYER_', 'VK_ADD_LAYER_', 'MTK_',
                                   'PVRCARBON_', 'LD_PRELOAD'))}
    env.update(LP_NUM_THREADS='2')
    env.update({key: str(value) for key, value in settings.items()})
    log = work / f'{label}.log'
    with log.open('wb') as stream:
        result = subprocess.run(command, env=env, cwd=work, stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT, timeout=300)
    text = log.read_text(errors='replace')
    if result.returncode or 'PVRCarbon|ERROR:' in text:
        raise RuntimeError(f'{label} failed, see {log}')
    return text


def observe(work, label):
    return dict(VK_LAYER_PATH=OBSERVER, VK_INSTANCE_LAYERS='VK_LAYER_MTKCarbon_check',
                MTK_CHECK_SIZE=SIZE, MTK_CHECK_FRAMES=FRAMES, MTK_CHECK_RAW=work / f'{label}.rgba')


def inspect(work, pvr, trace):
    transcript = work / trace.with_suffix('.txt').name
    run(work, trace.stem + '_export',
        [pvr / 'CLI/Linux_x86_64/PVRCarbonToTxt', '--single-line', '-o=' + str(transcript), trace])
    cycle = ['vkCmdDraw', 'vkCmdCopyImageToBuffer', 'vkQueueSubmit', 'vkQueueWaitIdle']
    calls, order, indices = Counter(), [], []
    for line in transcript.read_text().splitlines():
        match = re.match(r'^#\d+ Frame (\d+) Thread \d+ (vk\w+)\(', line)
        if not match:
            raise ValueError(f'unexpected transcript line in {transcript}')
        frame, name = match.groups()
        calls[name] += 1
        if name in cycle:
            order.append(name)
        if name == 'vkCmdDraw':
            if 'vertexCount = 6, instanceCount = 1, firstVertex = 2, firstInstance = 0' not in line:
                raise ValueError(f'changed CTS draw in {transcript}')
            indices.append(int(frame))
    single = ['vkCreateInstance', 'vkCreateDevice', 'vkDestroyDevice', 'vkDestroyInstance']
    if order != cycle * FRAMES or any(calls[n] != 1 for n in single):
        raise ValueError(f'expected a single Vulkan session and {FRAMES} draw/copy/submit/wait cycles')
    return dict(recording=trace.name, bytes=trace.stat().st_size,
                calls={n: calls[n] for n in single + cycle},
                sequential_frame_labels=indices == list(range(FRAMES)))


def compare(work):
    hashes = {}
    data = {}
    for source in SOURCES:
        path = work / f'{source}.rgba'
        if path.stat().st_size != FRAMES * SIZE:
            raise ValueError(f'{path.name} should contain exactly {FRAMES} RGBA8 frames')
        with path.open('rb') as stream:
            whole = hashlib.sha256()
            hashes[source] = []
            for _ in range(FRAMES):
                frame = stream.read(SIZE)
                whole.update(frame)
                hashes[source].append(hashlib.sha256(frame).hexdigest())
        data[source] = dict(bytes=FRAMES * SIZE, sha256=whole.hexdigest(),
                            unique_frames=len(set(hashes[source])))
    checks = []
    for left, right in DIRECTIONS + tuple(('native', s) for s in SOURCES[1:]):
        different = [i for i in range(FRAMES) if hashes[left][i] != hashes[right][i]]
        with (work / f'{left}.rgba').open('rb') as a, (work / f'{right}.rgba').open('rb') as b:
            byte_mismatch = [i for i in range(FRAMES) if a.read(SIZE) != b.read(SIZE)]
        checks.append(dict(source=left, compared=right, matched_sha256=FRAMES - len(different),
                           sha256_mismatches=different, byte_mismatches=byte_mismatch))
    frames = [dict(index=i, **{s: hashes[s][i] for s in SOURCES}) for i in range(FRAMES)]
    return data, checks, frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pvr', type=Path)
    parser.add_argument('executable', type=Path)
    parser.add_argument('work', type=Path)
    args = parser.parse_args()
    pvr, app, work = args.pvr.resolve(), args.executable.resolve(), args.work.resolve()
    work.mkdir(parents=True)
    run(work, 'native', [app, '--output', work / 'native.rgba'])
    pvr_trace, mtk_trace = work / 'pvr.pvrcbn', work / 'mtk.pvrcbn'
    settings = observe(work, 'pvr_live')
    # Both captures put the readback layer below the recorder. The adapted
    # app does not map its output buffer while recording.
    settings.update(VK_LAYER_PATH=f'{pvr}/Recorder/Vk/Linux_x86_64:{OBSERVER}',
                    VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon:VK_LAYER_MTKCarbon_check',
                    PVRCARBON_filename=pvr_trace, PVRCARBON_compress_bundle='none',
                    PVRCARBON_frame_grab_enable='false', PVRCARBON_frame_delimiters='vkQueueWaitIdle')
    run(work, 'pvr_live', [app], **settings)
    opts = ['--frames', str(FRAMES), '--buffer-size', str(SIZE)]
    run(work, 'mtk_play', [MTK, 'play', '--profile', 'offscreen', *opts,
                           '-o', work / 'mtk_play.rgba', pvr_trace])
    run(work, 'mtk_live', [MTK, 'record', '--profile', 'full', *opts,
                           '--live-buffer', work / 'mtk_live.rgba', '-o', mtk_trace, '--', app])
    log = run(work, 'pvr_play', [pvr / 'Player/Linux_x86_64/PVRCarbonPlayer', '--offscreen', mtk_trace],
              **observe(work, 'pvr_play'))
    if 'File loading has finished (0 errors' not in log:
        raise ValueError('PVRCarbonPlayer did not confirm a successful load')
    traces = [inspect(work, pvr, trace) for trace in (pvr_trace, mtk_trace)]
    data, checks, hashes = compare(work)
    passed = (all(trace['sequential_frame_labels'] for trace in traces) and
              all(s['unique_frames'] == FRAMES for s in data.values()) and
              all(not c['byte_mismatches'] and not c['sha256_mismatches'] for c in checks))
    report = dict(workload='Adapted VK-GL-CTS SimpleDraw triangle list with changing vertex colors',
                  source_revision=REVISION, stock_cts=False, passed=passed,
                  format='RGBA8_UNORM', width=160, height=90, frame_bytes=SIZE, frames=FRAMES,
                  boundary='vkQueueWaitIdle after vkCmdCopyImageToBuffer',
                  traces=traces, streams=data, comparisons=checks, frame_sha256=hashes)
    result = work / 'deqp1000-adapted.json'
    result.write_text(json.dumps(report, indent=2) + '\n')
    print(result)
    if not passed:
        raise SystemExit('frame comparison failed')
    print(f'{FRAMES} unique frames, all bytes and SHA-256 digests matched in both directions')


if __name__ == '__main__':
    main()
