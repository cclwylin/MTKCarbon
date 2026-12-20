#!/usr/bin/env python3
"""Compare 60 frames of SNL Aster Basin v3.1 in both standalone directions.

Use the Python environment and built v31vk directory from tests/record_snl.sh.
Example: python tests/snl60.py /path/to/v31vk /opt/PVRCarbon /new/results
Allow several GiB of temporary disk. Each application invocation renders the
entire sequence. Players receive only the trace and readback configuration.
Use --stage repeat on an existing run to investigate frame 18 with three
repeated native renders at each of one and two llvmpipe worker threads.
Use --threads 1 for a separate complete single-worker verification.
The report separates cross-playback from unrecorded native controls. A
nonzero exit after writing snl60.json flags any difference, including native.
"""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from PIL import Image

from bitexact import ROOT, SIZE, difference, digest, fingerprint


COUNT = 60
TIMES = [29 + i / 60 for i in range(COUNT)]
FRAME = SIZE[0] * SIZE[1] * 4
APPS = ('native', 'pvr-live', 'mtk-live')
PLAYERS = ('mtk-play', 'pvr-play', 'pvr-ref')
PAIRS = {
    'pvr_to_mtk': ('pvr-live', 'mtk-play'),
    'mtk_to_pvr': ('mtk-live', 'pvr-play'),
    'live_recordings': ('pvr-live', 'mtk-live'),
    'pvr_to_pvr': ('pvr-live', 'pvr-ref'),
    'players_on_pvr': ('pvr-ref', 'mtk-play'),
    'native_vs_pvr_recording': ('native', 'pvr-live'),
    'native_vs_mtk_recording': ('native', 'mtk-live'),
    'native_vs_mtk_playback': ('native', 'mtk-play'),
    'native_vs_pvr_playback': ('native', 'pvr-play'),
}
OPTIONS = ['--buffer-size', str(FRAME), '--frames', str(COUNT)]
OBSERVER = ROOT / 'tests/aster_readback'
TRACES = {'pvr': 'ref.pvrcbn', 'mtk': 'mtk.pvrcbn'}


def export_calls(args, writer):
    """Ask the official CLI for a small, ordered list of actual Vulkan calls."""
    log = args.output / f'{writer}-export.log'
    calls = args.output / f'{writer}.calls.txt'
    with log.open('xb') as sink:
        subprocess.run([args.pvr / 'CLI/Linux_x86_64/PVRCarbonToTxt', '--single-line',
                        '--export-arguments=0', '--export-results=0', '--export-uids=0',
                        '--export-frame-no=0', '--export-thread-ids=0', f'-o={calls}',
                        args.output / TRACES[writer]], cwd=args.output, stdin=subprocess.DEVNULL,
                       stdout=sink, stderr=subprocess.STDOUT, check=True, timeout=600)


def check_calls(folder, writer):
    """SNL shot 2 submits the image transfer immediately before each wait."""
    if 'File loading has finished (0 errors' not in (folder / f'{writer}-export.log').read_text():
        raise ValueError(f'{writer} command export did not finish')
    calls = (folder / f'{writer}.calls.txt').read_text().splitlines()
    expected = dict(vkCmdDraw=358, vkCmdDrawIndexed=6, vkCmdDrawIndirect=3,
                    vkCmdDispatch=7, vkCmdCopyImageToBuffer=1)
    current = Counter()
    frames = 0
    for name in calls:
        if name == 'vkQueueWaitIdle':
            if current != expected:
                raise ValueError(f'{writer} unexpected commands before wait {frames}: {current}')
            frames += 1
            current.clear()
        elif name in expected:
            current[name] += 1
    if (frames != COUNT or current or 'vkQueuePresentKHR' in calls
            or calls[0] != 'vkCreateInstance' or calls[-1] != 'vkDestroyInstance'):
        raise ValueError(f'incomplete or unexpected {writer} call stream')
    return dict(total=len(calls), waits=frames, commands_per_frame=expected)


def execute(args, stage):
    if stage.endswith('-calls'):
        export_calls(args, stage.split('-')[0])
        return
    folder, pvr = args.output, args.pvr
    raw = folder / f'{stage}.raw'
    base, other = folder / 'ref.pvrcbn', folder / 'mtk.pvrcbn'
    if raw.exists() or (stage == 'pvr-live' and base.exists()) or (stage == 'mtk-live' and other.exists()):
        raise FileExistsError(f'use a fresh output path for {stage}')
    env = {k: v for k, v in os.environ.items() if not k.startswith((
        'PVRCARBON_', 'SNL_', 'MTK_', 'VK_INSTANCE_LAYERS', 'VK_LAYER_', 'VK_ADD_LAYER_'))}
    env.update(LP_NUM_THREADS=str(args.threads), OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1',
               PATH=str(Path(sys.executable).parent) + os.pathsep + env['PATH'],
               BACKEND='system', PYTHONDONTWRITEBYTECODE='1')
    if stage not in ('mtk-play', 'mtk-live'):
        env.update(VK_LAYER_PATH=str(OBSERVER), VK_INSTANCE_LAYERS='VK_LAYER_MTKCarbon_check',
                   MTK_CHECK_SIZE=str(FRAME), MTK_CHECK_FRAMES=str(COUNT), MTK_CHECK_RAW=str(raw))
    if stage == 'repeat':
        for threads in ('1', '2'):
            target = folder / f'repeat-{threads}'
            target.mkdir()
            env.update(LP_NUM_THREADS=threads, MTK_CHECK_RAW=str(target / 'readback.raw'),
                       MTK_CHECK_FRAMES='3')
            cmd = ['bash', args.source / 'run.sh', '--width', str(SIZE[0]), '--save',
                   '--times', *([str(TIMES[18])] * 3), '--out', target]
            with (target / 'run.log').open('xb') as log:
                subprocess.run(cmd, cwd=target, env=env, stdin=subprocess.DEVNULL,
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
        return
    tool = [sys.executable, ROOT / 'MTKCarbon']
    if stage in APPS:
        command = ['bash', args.source / 'run.sh', '--width', str(SIZE[0]), '--save',
                   '--times', *map(str, TIMES), '--out', folder / stage]
        if stage == 'pvr-live':
            env.update(VK_INSTANCE_LAYERS='VK_LAYER_POWERVR_carbon:VK_LAYER_MTKCarbon_check',
                       VK_LAYER_PATH=f'{pvr}/Recorder/Vk/Linux_x86_64:{OBSERVER}',
                       PVRCARBON_filename=str(base), PVRCARBON_compress_bundle='zstd',
                       PVRCARBON_frame_grab_enable='false', PVRCARBON_frame_delimiters='vkQueueWaitIdle',
                       PVRCARBON_memory_tracking_mode='page_guard')
        elif stage == 'mtk-live':
            command = [*tool, 'record', '--profile', 'full', '--live-buffer', raw,
                       *OPTIONS, '-o', other, '--', *command]
    elif stage == 'mtk-play':
        command = [*tool, 'play', base, '--profile', 'offscreen', *OPTIONS, '-o', raw]
    else:
        command = [pvr / 'Player/Linux_x86_64/PVRCarbonPlayer', '--offscreen', '--preserve-alpha',
                   '--frame-delimiters=vkQueueWaitIdle', base if stage == 'pvr-ref' else other]
    print(stage, flush=True)
    work = folder / f'{stage}-work'
    work.mkdir()
    with (folder / f'{stage}.log').open('xb') as out:
        subprocess.run(command, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=out,
                       stderr=subprocess.STDOUT, check=True, timeout=1800)
    if raw.stat().st_size != COUNT * FRAME:
        raise ValueError(f'{stage} did not produce exactly {COUNT} readbacks')


def validate_source(folder, name, raw):
    # SNL's encode.py saves RGB after flipping the native rows. Confirm those
    # exact application images, then use raw staging bytes for all RGBA tests.
    app = folder / name
    summary = json.loads((app / 'summary.json').read_text())
    with (app / 'timings.csv').open(newline='') as f:
        rows = list(csv.DictReader(f))
    if summary['frames'] != COUNT or summary['size'] != list(SIZE) or len(rows) != COUNT:
        raise ValueError(f'{name}: unexpected application frame count or size')
    for i, row in enumerate(rows):
        png = app / f'frame_{i:03d}.png'
        if (int(row['index']) != i or float(row['time_s']) != TIMES[i]
                or fingerprint(png) != row['png_sha256']):
            raise ValueError(f'{name}: frame {i} metadata mismatch')
        rgba = Image.frombytes('RGBA', SIZE, raw[i * FRAME:(i + 1) * FRAME])
        expected = rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM).convert('RGB').tobytes()
        with Image.open(png) as frame:
            if frame.size != SIZE or frame.convert('RGB').tobytes() != expected:
                raise ValueError(f'{name}: application RGB mismatch at frame {i}')
    return dict(device=summary['device'], api=summary['api'], verified_pngs=COUNT)


def repeated_native(folder):
    controls = []
    for threads in (1, 2):
        target = folder / f'repeat-{threads}'
        if not target.is_dir():
            continue
        raw = (target / 'readback.raw').read_bytes()
        with (target / 'timings.csv').open(newline='') as f:
            times = [float(row['time_s']) for row in csv.DictReader(f)]
        if times != [TIMES[18]] * 3 or len(raw) != 3 * FRAME:
            raise ValueError(f'invalid native control in {target}')
        controls.append(dict(time_s=TIMES[18], lp_num_threads=threads,
                             sha256=[digest(raw[i:i + FRAME]) for i in range(0, len(raw), FRAME)]))
    return controls


def report(folder, threads):
    data = {}
    for stage in (*APPS, *PLAYERS):
        raw = folder / f'{stage}.raw'
        if raw.stat().st_size != COUNT * FRAME:
            raise ValueError(f'{stage} incomplete or excessive readback')
        data[stage] = raw.read_bytes()
        log = (folder / f'{stage}.log').read_text(errors='replace')
        if 'PVRCarbon|ERROR:' in log or (stage in ('pvr-ref', 'pvr-play') and
                ('File loading has finished (0 errors' not in log or 'PVRCarbon|Finished' not in log)):
            raise ValueError(f'{stage} reported playback or recording errors')
    applications = {k: validate_source(folder, k, data[k]) for k in APPS}
    traces = {}
    for writer, filename in TRACES.items():
        path = folder / filename
        with ZipFile(path) as archive:
            sizes = {member.filename: member.file_size for member in archive.infolist()}
        traces[writer] = dict(sha256=fingerprint(path), bytes=path.stat().st_size,
                              parts=sizes, calls=check_calls(folder, writer))
    frames = []
    for i, t in enumerate(TIMES):
        values = {k: v[i * FRAME:(i + 1) * FRAME] for k, v in data.items()}
        diffs = {key: difference(values[a], values[b]) for key, (a, b) in PAIRS.items()}
        frame = dict(index=i, time_s=t, sha256={k: digest(v) for k, v in values.items()},
                     differences=diffs)
        if any(d['bits'] for d in diffs.values()):
            pixels = []
            for offset in range(0, FRAME, 4):
                rgba = {k: v[offset:offset + 4].hex() for k, v in values.items()}
                if len(set(rgba.values())) > 1:
                    row, x = divmod(offset // 4, SIZE[0])
                    pixels.append(dict(x=x, png_y=SIZE[1] - 1 - row, raw_y=row, rgba=rgba))
                    if len(pixels) == 8:
                        break
            frame['first_differing_pixels'] = pixels
        frames.append(frame)
    unique = {k: len({row['sha256'][k] for row in frames}) for k in data}
    matches = {k: sum(row['differences'][k]['bits'] == 0 for row in frames) for k in PAIRS}
    totals = {key: {field: sum(row['differences'][key][field] for row in frames)
                    for field in ('bits', 'bytes', 'pixels', 'alpha_bytes')} for key in PAIRS}
    cross = all(matches[k] == COUNT for k in ('pvr_to_mtk', 'mtk_to_pvr'))
    native = all(v == COUNT for k, v in matches.items() if k.startswith('native_vs_'))
    result = dict(case='SNL Aster Basin v3.1', mode='standalone', count=COUNT, size=list(SIZE),
                  format='RGBA8', bytes_per_frame=FRAME, row_order='Vulkan staging buffer',
                  frame_delimiter='vkQueueWaitIdle', first_time_s=TIMES[0], step_s=1 / 60,
                  applications=applications, traces=traces, distinct_frames=unique, matches=matches,
                  comparison_pairs=PAIRS, total_differences=totals,
                  lp_num_threads=threads, repeated_native_controls=repeated_native(folder),
                  both_directions_bit_exact=cross, native_controls_bit_exact=native,
                  pvr_self_playback_bit_exact=matches['pvr_to_pvr'] == COUNT,
                  alpha_range={k: [min(v[3::4]), max(v[3::4])] for k, v in data.items()},
                  sha256={k: digest(v) for k, v in data.items()},
                  passed=all(n == COUNT for n in (*unique.values(), *matches.values())), frames=frames)
    (folder / 'snl60.json').write_text(json.dumps(result, indent=2) + '\n')
    print('Distinct frames', unique)
    print('Bit-exact frames', matches)
    if not result['passed']:
        failed = [k for k, count in {**unique, **matches}.items() if count != COUNT]
        raise SystemExit('See snl60.json for incomplete matches or duplicates in ' + ', '.join(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='built SNL v31vk directory')
    parser.add_argument('pvr', type=Path, help='PVRCarbon installation root')
    parser.add_argument('output', type=Path)
    parser.add_argument('--threads', type=int, choices=(1, 2), default=2,
                        help='llvmpipe workers per process, use the same value throughout a run')
    stages = (*APPS, *PLAYERS, 'pvr-calls', 'mtk-calls')
    parser.add_argument('--stage', choices=(*stages, 'repeat', 'report'),
                        help='run a single stage, preserving all previous stages')
    args = parser.parse_args()
    args.source, args.pvr, args.output = args.source.resolve(), args.pvr.resolve(), args.output.resolve()
    args.output.mkdir(exist_ok=bool(args.stage))
    if not args.stage:
        for stage in stages:
            execute(args, stage)
    elif args.stage != 'report':
        execute(args, args.stage)
        return
    report(args.output, args.threads)


if __name__ == '__main__':
    main()
