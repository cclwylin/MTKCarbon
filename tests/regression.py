#!/usr/bin/env python3
"""Run both capture/playback directions on real programs. Requires Pillow for PNG.

Set PVR (PVRCarbon installation root), DEQP, SASCHA and VKMARK (executables),
VKMARK_WINDOW_SYSTEM_DIR and VKMARK_DATA_DIR. Build tests/observe first.
Use a fresh output directory and the same lavapipe ICD for all processes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MTK = ROOT / 'MTKCarbon'
OBSERVER = ROOT / 'tests' / 'observe'
# All 72 regular (non-device-address, default queue) tests in this CTS build.
RANGES = {'whole': (0, 256), 'first_one': (0, 4), 'second_one': (4, 4),
          'second_part': (128, 128)}
GROUPS = ('suballocation', 'suballocation_bind_offset', 'dedicated_alloc')
NAMES = [f'{op}_buffer_{kind}' for op in ('fill', 'update') for kind in RANGES]
NAMES += [f'fill_buffer_vk_whole_size_{extra}_extra_bytes_offset_{offset}'
          for extra in range(4) for offset in range(0, 16, 4)]
DEQP = {f'{group}.{name}' for group in GROUPS for name in NAMES}
DIRECTIONS = ('PVRCarbon_to_MTKCarbon', 'MTKCarbon_to_PVRCarbon')
EXTENT = (160, 90)


def expected(case):
    # Independent of the recorder/decoder. See vktApiFillBufferTests.cpp,
    # generateBuffer(), generateExpectedResult() and populateTestSubgroup().
    if case in DEQP:
        action, kind = case.split('.')[1].split('_buffer_')
        if kind.startswith('vk_whole_size_'):
            extra, offset = map(int, kind[14:].split('_extra_bytes_offset_'))
            return b'\xff' * offset + b'\x01' * (256-offset) + b'\xff' * extra
        offset, size = RANGES[kind]
        data = bytearray(struct.pack('<64I', *(0xff000000 | x for x in range(64))))
        if action == 'fill':
            pattern = bytes(range(4)) * (size // 4)
        else:
            pattern = bytes(i % 255 for i in range(size))
        data[offset:offset+size] = pattern
        return data
    if case == 'sascha':
        # GLSL computeheadless/headless.comp runs Fibonacci on inputs 0..31.
        values = [0, 1]
        while len(values) < 32:
            values.append(values[-1] + values[-2])
        return struct.pack('<32I', *values)
    if case == 'vkmark':
        # RGBA8 UNORM conversion of (0.25, 0.5, 0.75, 1).
        return bytes((64, 128, 191, 255)) * (EXTENT[0] * EXTENT[1])
    raise ValueError(f'unknown case {case}')


def workload(case, args, work):
    if case in DEQP:
        # Isolate dEQP logs and caches without copying the shader resources.
        resources = args.deqp.parent / 'vulkan'
        if resources.is_dir():
            (work / 'vulkan').symlink_to(resources, target_is_directory=True)
        return [args.deqp, '--deqp-case=dEQP-VK.api.fill_and_update_buffer.' + case,
                f'--deqp-log-filename={work / "test.qpa"}']
    if case == 'sascha':
        return [args.sascha]
    return [args.vkmark, '--winsys', 'headless', '-s', '160x90',
            '-b', 'clear:duration=0:color=0.25,0.5,0.75,1']


def run(work, stage, argv, **overrides):
    # Never propagate a recorder/observer layer into the other process.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('PVRCARBON_', 'PVRC_', 'VK_LAYER_', 'VK_INSTANCE_LAYERS'))}
    env.update({k: str(v) for k, v in overrides.items()})
    log = work / f'{stage}.log'
    with log.open('xb') as f:
        proc = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                              stdout=f, stderr=subprocess.STDOUT, timeout=90)
    if proc.returncode:
        raise RuntimeError(f'{stage} returned {proc.returncode}, see {log.name}')
    return log.read_text(errors='replace')


def record(case, args, work, trace, original):
    app = workload(case, args, work)
    if original:
        run(work, 'record', app,
            VK_LAYER_PATH=args.pvr / 'Recorder/Vk/Linux_x86_64',
            VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon',
            PVRCARBON_filename=trace, PVRCARBON_compress_bundle='none',
            PVRCARBON_frame_grab_enable='false',
            PVRCARBON_frame_delimiters='vkQueuePresentKHR' if case == 'vkmark' else 'vkQueueWaitIdle')
    else:
        run(work, 'record', [MTK, 'record', '-o', trace, '--', *app])
    if case in DEQP:
        # Unmatched filters can exit successfully without running a single test.
        qpa = (work / 'test.qpa').read_text(errors='replace')
        if qpa.count('<Result StatusCode="Pass">') != 1 or case not in qpa:
            raise RuntimeError('expected exactly one passing dEQP case, see test.qpa')
    if not trace.is_file() or not trace.stat().st_size:
        raise RuntimeError('recording missing or empty, see record.log')


def play(case, args, work, trace, original, size):
    output = work / 'result.bin'
    if original:
        run(work, 'play', [MTK, 'play', trace, '-o', output])
    else:
        player = [args.pvr / 'Player/Linux_x86_64/PVRCarbonPlayer', '--offscreen']
        if case == 'vkmark':
            from PIL import Image
            log = run(work, 'play', [*player, '--capture-frames=0', '--preserve-alpha',
                      f'--capture-frames-path={work}', '--capture-frames-filename-template=frame_%frame',
                      trace])
            with Image.open(work / 'frame_0.png') as image:
                if image.size != EXTENT:
                    raise RuntimeError(f'unexpected screenshot extent {image.size}')
                output.write_bytes(image.convert('RGBA').tobytes())
        else:
            # The independent observer reads the Vulkan buffer from the vendor
            # player's device at destruction, after the recorded queue idle.
            log = run(work, 'play', [*player, trace],
                      VK_LAYER_PATH=OBSERVER, VK_INSTANCE_LAYERS='VK_LAYER_PVRC_observe',
                      PVRC_OBSERVE=output, PVRC_OBSERVE_SIZE=size)
        if 'File loading has finished (0 errors' not in log:
            raise RuntimeError('PVRCarbonPlayer did not report success, see play.log')
    return output.read_bytes()


def exercise(case, direction, args):
    work = args.output / case / direction
    work.mkdir(parents=True)
    trace = work / 'input.pvrcbn'
    reference = expected(case)
    row = dict(case=case, direction=direction, passed=False,
               expected_bytes=len(reference), expected_sha256=hashlib.sha256(reference).hexdigest())
    original = direction == DIRECTIONS[0]
    try:
        record(case, args, work, trace, original)
        row['capture_bytes'] = trace.stat().st_size
        observed = play(case, args, work, trace, original, len(reference))
        row.update(actual_bytes=len(observed), actual_sha256=hashlib.sha256(observed).hexdigest())
        if observed != reference:
            pos = next((i for i, (x, y) in enumerate(zip(reference, observed)) if x != y),
                       min(len(reference), len(observed)))
            raise RuntimeError(f'output differs at byte {pos}')
        row['passed'] = True
    except (OSError, RuntimeError, ImportError, subprocess.SubprocessError, ValueError) as error:
        row['error'] = str(error)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new results directory')
    for key in ('PVR', 'DEQP', 'SASCHA', 'VKMARK'):
        parser.add_argument('--' + key.lower(), type=Path, default=os.environ.get(key),
                            required=not os.environ.get(key), help=f'override {key} path')
    args = parser.parse_args()
    for key, value in vars(args).items():
        setattr(args, key, value.expanduser().resolve())
    try:
        args.output.mkdir(parents=True)
    except OSError as error:
        parser.error(f'use a new output directory: {error}')

    jobs = [(case, direction) for case in [*sorted(DEQP), 'sascha', 'vkmark']
            for direction in DIRECTIONS]
    rows = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for row in pool.map(lambda job: exercise(*job, args), jobs):
            rows.append(row)
            status = 'PASS' if row['passed'] else 'FAIL ' + row['error']
            print(row['case'], row['direction'], status, flush=True)
    passed = sum(row['passed'] for row in rows)
    report = dict(total=len(rows), passed=passed, failed=len(rows) - passed, results=rows)
    path = args.output / 'report.json'
    path.write_text(json.dumps(report, indent=2) + '\n')
    print(f'{passed}/{len(rows)} passed. {path}')
    return 0 if passed == len(rows) else 1


if __name__ == '__main__':
    sys.exit(main())
