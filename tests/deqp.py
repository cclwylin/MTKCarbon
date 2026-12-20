#!/usr/bin/env python3
"""Run the dEQP Vulkan buffer tests on Mesa in both directions.

Build MTKCarbon and tests/observe first. Set PVR, DEQP and VK_DRIVER_FILES.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from regression import DEQP, DIRECTIONS, MTK, exercise, play, run

COPY_PREFIX = 'dEQP-VK.api.copy_and_blit.core.buffer_to_buffer_with_offset.'
COPY = [COPY_PREFIX + f'{src}_{dst}' for src in range(8) for dst in range(8)]
REGIONS = [f'dEQP-VK.api.copy_and_blit.{mode}.buffer_to_buffer.{op}'
           for mode in ('core', 'dedicated_allocation')
           for op in ('partial', 'whole', 'regions', 'unaligned_regions', 'whole_large',
                      'partial_large', 'partial_large_unaligned_size', 'unaligned_regions_large')]


def expected_copy(name):
    # addCopyBufferToBufferTests() initializes the byte source to 255.
    case = name.rsplit('.', 1)[1]
    if name in REGIONS:
        source_size, dest_size, copies = {
            'whole_large': (4096, 4096, [(0, 4096)]),
            'partial_large': (4096, 4096, [(2048, 2048)]),
            'partial_large_unaligned_size': (8192, 8192, [(2048, 4097)]),
            'unaligned_regions_large': (8192, 8192, [(1 + 1024*i, 2 + 256*i) for i in range(5)]),
            'partial': (16, 16, [(4, 1)]),
            'whole': (64, 64, [(0, 64)]),
            'regions': (16, 272, [(i * 16, i) for i in range(1, 17)]),
            'unaligned_regions': (32, 32, [(1 + 5*i, 2+i) for i in range(4)]),
        }[case]
        result = bytearray(dest_size)
        for offset, count in copies:
            result[offset:offset+count] = b'\xff' * count
        return b'\xff' * source_size, result

    # VK-GL-CTS c9056165, vktApiCopyBufferToBufferTests.cpp, bufferOffsetTest().
    src, dst = map(int, case.split('_'))
    initial = bytes(range(100, 228))
    result = bytearray(128)
    for i in range(8):
        start = i * 16
        result[start+dst:start+dst+i+1] = initial[start+src:start+src+i+1]
    return initial, result


def exercise_copy(name, direction, args):
    work = args.output / name / direction
    work.mkdir(parents=True)
    trace = work / 'input.pvrcbn'
    source, reference = expected_copy(name)
    row = dict(case=name, direction=direction, passed=False,
               expected_bytes=len(reference), expected_sha256=sha256(reference).hexdigest())
    resources = args.deqp.parent / 'vulkan'
    if resources.is_dir():
        (work / 'vulkan').symlink_to(resources, target_is_directory=True)
    app = [args.deqp, '--deqp-case=' + name, '--deqp-log-filename=test.qpa']
    try:
        original = direction == DIRECTIONS[0]
        if original:
            run(work, 'record', app, VK_LAYER_PATH=args.pvr / 'Recorder/Vk/Linux_x86_64',
                VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon',
                PVRCARBON_filename=trace, PVRCARBON_compress_bundle='none',
                PVRCARBON_frame_grab_enable='false', PVRCARBON_frame_delimiters='vkQueueWaitIdle')
        else:
            run(work, 'record', [MTK, 'record', '-o', trace, '--', *app])
        qpa = (work / 'test.qpa').read_text(errors='replace')
        if qpa.count('<Result StatusCode="Pass">') != 1 or name not in qpa:
            raise RuntimeError('expected one passing dEQP case, see test.qpa')
        row['capture_bytes'] = trace.stat().st_size
        # Both traces contain a source and destination. The destination is
        # created second. The vendor observer retains the final matching bind.
        if original:
            output = work / 'result'
            run(work, 'play', [MTK, 'play', trace, '-o', output])
            if (output / '0.bin').read_bytes() != source:
                raise RuntimeError('source bytes changed')
            observed = (output / '1.bin').read_bytes()
        else:
            observed = play(name, args, work, trace, False, len(reference))
        row.update(actual_bytes=len(observed), actual_sha256=sha256(observed).hexdigest())
        if observed != reference:
            raise RuntimeError('destination differs, see result and expected_copy')
        row['passed'] = True
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        row['error'] = str(error)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new results directory')
    for key in ('PVR', 'DEQP'):
        parser.add_argument('--' + key.lower(), type=Path, default=os.environ.get(key),
                            required=not os.environ.get(key))
    parser.add_argument('--group', choices=['fill', 'copy', 'regions', 'all'], default='all')
    args = parser.parse_args()
    for key in ('output', 'pvr', 'deqp'):
        setattr(args, key, getattr(args, key).expanduser().resolve())
    args.output.mkdir(parents=True)
    jobs = []
    if args.group in ('fill', 'all'):
        jobs.extend((exercise, case, d) for case in sorted(DEQP) for d in DIRECTIONS)
    if args.group in ('copy', 'all'):
        jobs.extend((exercise_copy, case, d) for case in COPY for d in DIRECTIONS)
    if args.group in ('regions', 'all'):
        jobs.extend((exercise_copy, case, d) for case in REGIONS for d in DIRECTIONS)
    rows = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for row in pool.map(lambda job: job[0](*job[1:], args), jobs):
            rows.append(row)
            print(row['case'], row['direction'], 'PASS' if row['passed'] else row['error'], flush=True)
    passed = sum(row['passed'] for row in rows)
    report = dict(total=len(rows), passed=passed, failed=len(rows) - passed, results=rows)
    (args.output / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(f'{passed}/{len(rows)} passed')
    return int(passed != len(rows))


if __name__ == '__main__':
    raise SystemExit(main())
