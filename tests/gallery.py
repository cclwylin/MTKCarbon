#!/usr/bin/env python3
"""Build one offline HTML report. Exit 1 after writing if any case is incomplete or differs."""
import argparse
import base64
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
import re

from PIL import Image

from bitexact import NAMES, SIZE, difference, digest, fingerprint, image

# Pin the cohort independently of the result files so missing runs cannot disappear.
EXCLUDED = {
    'computeheadless', 'conservativeraster', 'descriptorbuffer', 'descriptorheap',
    'descriptorheapuntyped', 'deviceaddresscommands', 'fragmentshaderbarycentrics',
    'hostimagecopy', 'raytracinggltf', 'raytracingtextures', 'variablerateshading',
}
ZERO = dict(bits=0, bytes=0, pixels=0, alpha_bytes=0)


def png(im):
    buf = BytesIO()
    im.save(buf, 'PNG', optimize=True)
    return base64.b64encode(buf.getvalue()).decode('ascii')


class Case:
    def __init__(self, name, assets):
        self.name = name
        self.assets = assets
        self.size = (1024, 1024) if name == 'renderheadless' else SIZE
        self.frames = {}
        self.errors = []
        self.mismatch = False

    def load(self, file, expected):
        try:
            data = json.loads(file.read_text())
            if isinstance(data, expected):
                return data
            raise ValueError('格式錯誤')
        except (OSError, ValueError) as exc:
            self.errors.append(f'{file.name} 無法讀取（{exc}）')
            return expected()

    def frame(self, path, sha=None):
        try:
            if self.size == SIZE:
                raw = image(path)
            else:
                raw = path.read_bytes()
                if len(raw) != 4 * self.size[0] * self.size[1]:
                    raise ValueError('RGBA8 長度不符')
            key = digest(raw)
            if sha is not None and key != sha:
                self.errors.append(f'{path.parent.name}/{path.name} 的 SHA-256 與紀錄不符')
            if key not in self.assets:
                im = Image.frombytes('RGBA', self.size, raw)
                # Split before embedding to preserve RGB under fully transparent pixels.
                self.assets[key] = [png(im.convert('RGB')), png(im.getchannel('A'))]
            return raw
        except (OSError, ValueError) as exc:
            self.errors.append(f'{path.parent.name}/{path.name} 無法讀取（{exc}）')
            return None

    def compare(self, a, b):
        if a is None or b is None:
            return None
        if a == b:
            return ZERO
        self.mismatch = True
        return difference(a, b)

    def presented(self, root, recording):
        specs = {
            'reference': [('native.rgba', 'native'), ('pvr_0.png', 'pvr')],
            'play': [('out.rgba', 'mtk')],
            'record': [('live.rgba', 'live'), ('pvr_0.png', 'pvr')],
        }
        reference = None
        rows = {}
        for stage, files in specs.items():
            row = rows[stage] = self.load(root / (stage + '.json'), dict)
            folder = row.get('directory')
            if stage == 'reference':
                reference = folder
            elif row and row.get('reference_directory') != reference:
                self.errors.append(f'{stage} 採用不同的基準目錄')
            if row and row.get('status') not in ('match', 'mismatch'):
                self.errors.append(f"{stage} 未完成　{str(row.get('error', ''))[:400]}")
            if not isinstance(folder, str) or not re.fullmatch(stage + r'(?:\.[0-9]+)?', folder):
                if row or not self.errors:
                    self.errors.append(f'{stage} 目錄未指定或格式錯誤')
                self.frames.update({stage + '/' + key: None for _, key in files})
                continue
            for fname, key in files:
                sha = row.get(key + '_sha256')
                if sha is None:
                    self.errors.append(f'{folder}/{fname} 缺少 SHA-256')
                self.frames[stage + '/' + key] = self.frame(root / folder / fname, sha)

        native, oracle, play, live, vendor = self.frames.values()
        control = self.load(recording / 'reference.json', dict)
        source = self.frame(recording / 'live.rgba', control.get('live_sha256'))
        if (control.get('status') != 'control' or native is None
                or control.get('native_sha256') != digest(native)
                or control.get('difference') != self.compare(native, source)):
            self.errors.append('PVRCarbon 錄製時的影像與基準紀錄不符')
        if (source is None or control.get('live_sha256') != digest(source)
                or rows['play'].get('recorder_sha256') != digest(source)):
            self.errors.append('PVRCarbon 錄製時的 SHA-256 與播放測試紀錄不符')
        trace = recording / 'reference.pvrcbn'
        try:
            if (control.get('bytes') != trace.stat().st_size
                    or control.get('trace_sha256') != rows['play'].get('trace_sha256')
                    or control.get('trace_sha256') != fingerprint(trace)):
                self.errors.append('PVRCarbon 錄製檔與播放測試紀錄不符')
        except OSError as exc:
            self.errors.append(f'PVRCarbon 錄製檔無法讀取（{exc}）')
        self.frames = dict(native=native, pvr_live=source, play=play, mtk_live=live,
                           vendor=vendor, oracle=oracle)
        checks = {
            'reference': dict(difference=self.compare(native, oracle)),
            'play': dict(difference=self.compare(oracle, play), vs_native=self.compare(native, play),
                         vs_recorder=self.compare(source, play)),
            'record': dict(difference=self.compare(live, vendor), vs_native=self.compare(native, vendor),
                           live_vs_native=self.compare(native, live)),
        }
        for stage, measurements in checks.items():
            row = rows[stage]
            for metric, result in measurements.items():
                if result is not None and row.get(metric) != result:
                    self.errors.append(f'{stage} 的 {metric} 與影像不符')
            primary = measurements['difference']
            if primary and row.get('status') != ('mismatch' if primary['bits'] else 'match'):
                self.errors.append(f'{stage} 狀態與影像不符')

    def headless(self, root):
        rows = self.load(root / 'renderheadless.json', list)
        tests = {r.get('test'): r for r in rows if isinstance(r, dict) and isinstance(r.get('test'), str)}
        if len(tests) != len(rows):
            self.errors.append('renderheadless.json 的測試名稱重複或格式錯誤')
        for key in ('native', 'pvr_live', 'play', 'mtk_live', 'vendor', 'oracle', 'roundtrip'):
            self.frames[key] = self.frame(root / (key + '.rgba'))
        native = self.frames['native']
        clear = bytes((0, 0, 51, 255))
        background = clear * (1024 * 1024)
        if native and (native == background or native[:4] != clear):
            self.errors.append('原生輸出缺少幾何圖形或背景色不符')

        def verify(test, actual, expected):
            delta = self.compare(actual, expected)
            if delta is None:
                return
            evidence = dict(passed=not delta['bits'], bytes=len(actual), different_bytes=delta['bytes'],
                            different_alpha_bytes=delta['alpha_bytes'], actual_sha256=digest(actual),
                            expected_sha256=digest(expected))
            if any(tests.get(test, {}).get(k) != v for k, v in evidence.items()):
                self.errors.append(test + ' 缺少紀錄或與影像不符')
            if delta['bits']:
                self.errors.append(f"{test} 差異 {delta['bits']} 位元")

        pvr_source = self.frames['pvr_live']
        mtk_source = self.frames['mtk_live']
        blank = self.frame(root / 'mtk_live_no_draw.rgba')
        verify('PVRCarbon_live', pvr_source, native)
        verify('MTKCarbon_live', mtk_source, native)
        verify('MTKCarbon_live_no_draw', blank, background)
        for engine, pvr, mtk in [('PVRCarbon', 'oracle', 'vendor'), ('MTKCarbon', 'play', 'roundtrip')]:
            verify('PVRCarbon_to_' + engine, self.frames[pvr], pvr_source)
            verify('MTKCarbon_to_' + engine, self.frames[mtk], mtk_source)
            verify('MTKCarbon_to_' + engine + '_no_draw', self.frame(root / (mtk + '_no_draw.rgba')), blank)
        alpha = self.frame(root / 'alpha_vendor.rgba')
        if alpha and native and (set(alpha[3::4]) != {64, 255}
                                 or any(alpha[i::4] != native[i::4] for i in range(3))):
            self.errors.append('Alpha 對照組未保留 RGB 或透明度不符')
        verify('PVRCarbon_to_MTKCarbon_alpha', self.frame(root / 'alpha_play.rgba'), alpha)

    def result(self):
        keys = ['native', 'pvr_live', 'play', 'mtk_live', 'vendor', 'oracle']
        if self.name == 'renderheadless':
            keys.append('roundtrip')
        frames = [self.frames[k] for k in keys]
        native = [self.compare(frames[0], x) for x in frames[1:]]
        pairs = [self.compare(frames[1], frames[2]), self.compare(frames[3], frames[4])]
        state = 'diff' if self.mismatch else ('error' if self.errors or None in frames else 'ok')
        return dict(name=self.name, size=self.size, state=state, errors=self.errors,
                    ids=[digest(x) if x else None for x in frames], native=native, pairs=pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exact', type=Path, help='output root of bitexact.py')
    parser.add_argument('headless', type=Path, help='output directory of regression_render.py')
    parser.add_argument('output', type=Path, help='HTML file to create')
    parser.add_argument('--recordings', type=Path, help='PVRCarbon live images and traces from record_rgba.py')
    args = parser.parse_args()
    recordings = args.recordings or args.exact.parent / 'rec-exact'
    names = sorted(set(NAMES) - EXCLUDED)
    if len(names) != 90 or 'renderheadless' not in names:
        parser.error('unexpected Sascha sample roster, check tests/sascha.txt')
    assets, cases = {}, []
    for name in names:
        case = Case(name, assets)
        if name == 'renderheadless':
            case.headless(args.headless)
        else:
            case.presented(args.exact / name, recordings / name)
        cases.append(case.result())
    data = json.dumps(dict(cases=cases, assets=assets), ensure_ascii=False, separators=(',', ':'))
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    if (args.exact.parent / 'computecullandlod.patch').is_file():
        template = template.replace('Vulkan　/　RGBA8', 'Vulkan　/　RGBA8　·　computecullandlod 使用同步修正版')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(template.replace('@@DATA@@', data.replace('<', r'\u003c')), encoding='utf-8')
    counts = Counter(row['state'] for row in cases)
    print(args.output, args.output.stat().st_size, 'bytes', dict(counts))
    return int(counts['ok'] != len(names))


if __name__ == '__main__':
    raise SystemExit(main())
