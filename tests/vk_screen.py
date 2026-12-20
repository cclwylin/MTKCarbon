#!/usr/bin/env python3
"""Distributed dEQP-VK native screening. No recording or replay layers.

Generate the catalogue with tests/vk_groups.py index. Use the matching executable
and Vulkan data for the same build. Reports include every selected row, including
cases not reached before a batch limit. Rerun with the same output to resume.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
import hashlib
from html import unescape
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

REV = 'c9056165c920332b4a208142a567b50b7fe3ed51'
# Earlier small runs selected mostly unsupported cases in these families.
FIRST = ('image', 'texture', 'binding_model', 'spirv_assembly', 'memory_model',
         'rasterization', 'ray_tracing_pipeline', 'draw', 'ycbcr', 'memory',
         'drm_format_modifiers', 'wsi', 'image_processing', 'fragment_shading_rate',
         'cooperative_vector', 'data_graph', 'depth', 'fragment_shader_interlock',
         'fragment_shading_barycentric', 'postmortem', 'protected_memory',
         'shader_abort', 'sparse_resources', 'tensor', 'video', 'synchronization',
         'synchronization2', 'compute', 'api', 'query_pool', 'shader_object', 'graphicsfuzz')
LIMIT = 1000
WAVES = (8, 9, 10, 7, 5, 6, 10)
FLAGS = ['--deqp-caselist-file=run.list', '--deqp-log-filename=run.qpa',
         '--deqp-log-images=disable', '--deqp-log-shader-sources=disable',
         '--deqp-shadercache=disable', '--deqp-log-flush=enable']


def sample(args, group):
    count = args.counts[group]
    n = min(count, LIMIT)
    selected = {((2 * i + 1) * count) // (2 * n) for i in range(n)}
    rows = []
    with gzip.open(args.index / (group + '.gz'), 'rt') as f:
        for pos, line in enumerate(f):
            if pos in selected:
                name = line.strip()
                if not name.startswith('dEQP-VK.' + group + '.'):
                    raise ValueError(name)
                rows.append((pos, name))
    if pos + 1 != count or len(rows) != n or len({v for _, v in rows}) != n:
        raise ValueError(f'{group} catalogue mismatch')
    # First wave evenly spans the roster. Later waves fill in the gaps.
    a = [r for i, r in enumerate(rows) if i % 32 == 0]
    b = [r for i, r in enumerate(rows) if i % 32 and i % 5 == 0]
    c = [r for i, r in enumerate(rows) if i % 32 and i % 5]
    return [a, b, c]


def parse(path, names, cause):
    results = {}
    if not path.is_file():
        return results
    data = path.read_text(errors='replace')
    if not data:
        return results
    if '#sessionInfo releaseName ' + REV not in data:
        raise ValueError('wrong CTS revision')
    for item in data.split('#beginTestCaseResult ')[1:]:
        name = item.splitlines()[0]
        if name not in names or name in results:
            raise ValueError(f'unexpected QPA name {name!r}')
        match = re.search(r'<Result StatusCode="([^"]+)">([^<]*)</Result>', item)
        if match and '#endTestCaseResult' in item:
            status, reason = match.groups()
            reason = '' if status == 'Pass' else ' '.join(reason.split())[:180]
            results[name] = [status, reason]
        else:
            results[name] = ['Interrupted', cause or 'incomplete QPA']
    return results


def probe(args, task):
    group, wave, roster = task
    if not roster:
        return
    cache = args.out / f'{group}-{wave}.json'
    if cache.exists():
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith((
        'VK_LAYER_', 'VK_ADD_LAYER_', 'VK_INSTANCE_LAYERS', 'PVRCARBON_', 'MTK_',
        'VK_LOADER_LAYERS_', 'LD_PRELOAD'))}
    env.update(LP_NUM_THREADS='1', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1',
               MESA_SHADER_CACHE_DIR=str(args.out / 'cache'), MESA_SHADER_CACHE_MAX_SIZE='32M')
    with tempfile.TemporaryDirectory(dir=args.out) as d:
        work = Path(d)
        (work / 'vulkan').symlink_to(os.path.relpath(args.data, work), target_is_directory=True)
        names = [r[1] for r in roster]
        (work / 'run.list').write_text('\n'.join(names) + '\n')
        command = ['prlimit', '--as=4294967296', '--fsize=67108864', '--core=0', '--',
                   args.deqp, *FLAGS]
        cause = ''
        start = time.monotonic()
        try:
            proc = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env=env, timeout=WAVES[wave])
            if proc.returncode:
                cause = f'exit {proc.returncode}'
        except subprocess.TimeoutExpired:
            cause = 'timeout'
        elapsed = round(time.monotonic() - start, 3)
        found = parse(work / 'run.qpa', set(names), cause)
        if not cause and len(found) != len(names):
            cause = 'missing QPA rows'
        rows = [[idx, name, *found.get(name, ['NotReached', cause])] for idx, name in roster]
    obj = dict(group=group, wave=wave, elapsed=elapsed, cause=cause, rows=rows)
    tmp = cache.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj))
    tmp.replace(cache)
    print(group, wave, elapsed, cause, dict(Counter(r[2] for r in rows)), flush=True)


def run(args):
    priority = [*FIRST, *(g for g in args.counts if g not in FIRST)]
    groups = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = []
        for group in priority:
            groups[group] = sample(args, group)
            futures.append(pool.submit(probe, args, (group, 0, groups[group][0])))
        for wave in (1, 2):
            for group in priority:
                futures.append(pool.submit(probe, args, (group, wave, groups[group][wave])))
        for future in futures:
            future.result()


def focus(args):
    # If a resource-intensive case stopped the first batch, try unrelated
    # cases from its unexecuted tail without repeating completed cases.
    branches = {'memory': ('binding.', 'mapping.', 'pipeline_barrier.'),
                'api': ('copy_and_blit.', 'info.'),
                'ray_tracing_pipeline': ('callable_shader.', 'trace_rays_cmds.', 'inside_aabbs.')}
    for group, keys in branches.items():
        data = json.loads((args.out / f'{group}-0.json').read_text())
        names = [(idx, name) for idx, name, status, _ in data['rows']
                 if status == 'NotReached' and name.split('.', 2)[2].startswith(keys)]
        probe(args, (group, 3, names))



def merge(args, group):
    rows = {}
    for wave in range(len(WAVES)):
        path = args.out / f'{group}-{wave}.json'
        if not path.exists():
            continue
        obj = json.loads(path.read_text())
        if (obj['group'], obj['wave']) != (group, wave):
            raise ValueError(f'mismatched cache {path}')
        for index, name, status, reason in obj['rows']:
            previous = rows.get(index)
            if previous and (previous[0] != name or previous[1] != 'NotReached'):
                raise ValueError(f'duplicate executed case {name}')
            rows[index] = name, status, reason, wave, obj['cause']
    return rows


def basic(args):
    # Try smaller alternative workloads where distributed samples primarily
    # exercise device addresses, compressed images or multi-queue pipelines.
    for group in ('binding_model', 'texture', 'synchronization', 'synchronization2', 'memory'):
        rows = merge(args, group)
        if len(rows) != min(args.counts[group], LIMIT):
            raise ValueError(f'{group} base batches are not complete')
        names = [(idx, row[0]) for idx, row in rows.items() if row[1] == 'NotReached'
                 and any(k in row[0] for k in ('.descriptor_copy.', '.filtering.2d.sizes.',
                                              '.pipeline_barrier.', '_read_copy_buffer.buffer_'))]
        roster = sorted(sorted(names, key=lambda x: (len(x[1]), x[0]))[:6])
        probe(args, (group, 4, roster))


def rescue(args):
    # Fill gaps left by timed-out batches, prioritizing productive groups.
    def run_one(group):
        rows = merge(args, group)
        if len(rows) != min(args.counts[group], LIMIT):
            raise ValueError(f'{group} base batches are not complete')
        for wave, size in ((5, 48), (6, 256)):
            if wave == 6:
                rows = merge(args, group)
                if sum(v[1] == 'Pass' for v in rows.values()) < 100:
                    return
            remaining = [(index, row[0]) for index, row in sorted(rows.items())
                         if row[1] == 'NotReached' and '.allocation.random.' not in row[0]]
            if not remaining:
                return
            n = min(size, len(remaining))
            roster = [remaining[((2 * i + 1) * len(remaining)) // (2 * n)] for i in range(n)]
            probe(args, (group, wave, roster))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run_one, args.counts))


def native_rows(args):
    for group, total in args.counts.items():
        rows = merge(args, group)
        expected = {i: name for batch in sample(args, group) for i, name in batch}
        if {i: row[0] for i, row in rows.items()} != expected:
            raise ValueError(f'{group}: incomplete selection')
        yield group, total, rows


def report(args):
    selected = list(native_rows(args))
    batches = Counter(json.loads(path.read_text())['cause'] or 'exit 0'
                      for group in args.counts for path in args.out.glob(f'{group}-[0-9].json'))
    totals = Counter()
    positive, full, entered, failures = [], [], [], []
    table = []
    path = args.out / 'vk-screen.csv.gz'
    with gzip.open(path, 'wt', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(('group', 'index_0', 'case', 'native', 'detail', 'batch_0', 'batch_exit'))
        for group, total, rows in selected:
            for index, (name, status, detail, wave, exit_reason) in sorted(rows.items()):
                writer.writerow((group, index, name, status, unescape(detail), wave,
                                 exit_reason or 'exit 0'))
            counts = Counter(row[1] for row in rows.values())
            totals.update(counts)
            if counts['Pass']:
                positive.append(group)
            if counts['Fail']:
                failures.append(f"`{group}` {counts['Fail']} 個")
            if len(rows) == total and not counts['Interrupted'] and not counts['NotReached']:
                full.append(group)
            if counts['NotReached'] < len(rows):
                entered.append(group)
            other = sum(n for k, n in counts.items()
                        if k not in ('Pass', 'Fail', 'NotSupported', 'Interrupted', 'NotReached'))
            table.append(f"| {group} | {total:,} | {len(rows):,} | {counts['Pass']:,} | "
                         f"{counts['Fail']:,} | {counts['NotSupported']:,} | {other:,} | "
                         f"{counts['Interrupted']:,} | "
                         f"{counts['NotReached']:,} |")
    missing = [group for group in args.counts if group not in positive]
    complete = sum(totals.values()) - totals['Interrupted'] - totals['NotReached']
    digest = hashlib.sha256(args.deqp.read_bytes()).hexdigest()
    lines = [
        '# dEQP-VK 原生支援範圍抽測',
        '',
        f"在 Mesa lavapipe 上檢查 {len(entered)} 個頂層群組。從 {sum(args.counts.values()):,} 個測項中"
        f"選出 {sum(totals.values()):,} 個不同名稱，取得 {complete:,} 筆完整 QPA 結果。"
        f"其中 {totals['Pass']:,} 個測項通過，分布在 {len(positive)} 個群組。"
        f"有 {len(full)} 個群組的所有測項都取得完整結果。",
        '',
        '本輪直接執行 dEQP-VK，未啟用錄製、播放或讀回觀測層。'
        '原生 Pass 只表示該程式在此環境回報通過。是否有可讀回的輸出、錄放能否逐位元重現，需另行驗證。',
        '',
        '## 結果',
        '',
        *[f'- `{k}` {n:,} 個' for k, n in sorted(totals.items())],
        '',
        *(['原生程式明確回報 Fail 的群組為 ' + '、'.join(failures) + '。', ''] if failures else []),
        '本輪各批程序的結束狀態為 ' + '、'.join(
            f'`{k}` {v} 批' for k, v in sorted(batches.items())) + '。',
        '',
        '此輪尚未觀察到通過測項的群組包括 ' + '、'.join(f'`{g}`' for g in missing) +
        '。抽測無法判定未執行的測項是否支援。',
        '',
        '| 群組 | 目錄 | 選取 | Pass | Fail | NotSupported | 其他完整結果 | 中斷 | 無開始標記 |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
        *table,
        '',
        '## 判讀與重現',
        '',
        '每組至多選取 1,000 個案例。依原始目錄順序等分後取每一段的中點，'
        '不足 1,000 個則全部選入。先取每 32 個中的第一個，再取剩餘索引為 5 倍數的案例，'
        '第三批送入其餘案例。每批分別限時 8、9、10 秒。若首批中斷，另從 memory、api、'
        'ray_tracing_pipeline 尚未進入的分支各試一批，限時 7 秒。'
        '另從五組的描述集複製、紋理過濾、同步和記憶體屏障等分支各選至多 6 個案例，限時 5 秒。最後從各組仍未進入的案例中均勻選至多 48 個再試，排除名稱含 `.allocation.random.` 的測項，每批限時 6 秒。'
        '對已通過至少 100 個測項的群組，再從未進入的測項中均勻取至多 256 個，限時 10 秒。',
        '',
        '本輪限制在兩個 CPU 核心上，`LP_NUM_THREADS=1`。每個程序的虛擬記憶體上限為 4 GiB，'
        '單檔上限為 64 MiB，關閉 core dump、影像及著色器原始碼日誌。'
        '`Interrupted` 表示 QPA 有開始標記但缺少完整結果，`NotReached` 表示 QPA 無開始標記。'
        '兩者都不計為 Pass、Fail 或 NotSupported。逾時與資源限制會影響實際完成的數量。',
        '',
        '[完整清單 CSV.gz](vk-screen.csv.gz) 每個選取的名稱只有一列。'
        '`index_0` 為群組內由零起算的索引，`batch_0` 為最後送入的批次。'
        '`native` 是個別案例狀態，`batch_exit` 是該程序的結束原因。'
        '若某批在後續案例逾時，先前已取得完整結果的案例仍保留。'
        '`exit -25` 表示 Linux 的 SIGXFSZ 檔案大小限制，`exit -11` 表示程序收到 SIGSEGV。',
        '',
        f'dEQP 修訂版 `{REV}`，可執行檔 SHA-256 為 `{digest}`。'
        '使用 Linux、Python 3、util-linux 的 prlimit 與相符的 vulkan 資料目錄。'
        '將 `VK_DRIVER_FILES` 指向 lavapipe ICD，`DEQP` 設為 deqp-vk 的絕對路徑，'
        '`DATA` 設為其 vulkan 目錄的絕對路徑。建議使用新的輸出目錄。',
        '',
        '```bash',
        'mkdir vk-list',
        'ln -s "$DATA" vk-list/vulkan',
        '(cd vk-list && "$DEQP" --deqp-runmode=stdout-caselist --deqp-log-filename=full.qpa | gzip > vk-full.txt.gz)',
        'python3 tests/vk_groups.py index catalog --listing vk-list/vk-full.txt.gz',
        'python3 tests/vk_screen.py catalog --deqp "$DEQP" --data "$DATA" --out screen',
        '```',
    ]
    (args.out / 'vk-screen.md').write_text('\n'.join(lines) + '\n')
    print('Families with results', len(entered), 'with native Pass', len(positive))
    print(dict(totals))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('index', type=Path)
    parser.add_argument('--deqp', required=True, type=Path)
    parser.add_argument('--data', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--report', action='store_true', help='only merge previously saved batch results')
    args = parser.parse_args()
    args.data, args.out, args.deqp = args.data.resolve(), args.out.resolve(), args.deqp.resolve()
    args.counts = json.loads((args.index / 'counts.json').read_text())
    if not args.data.is_dir() or not args.deqp.is_file() or not set(FIRST).issubset(args.counts):
        parser.error('check matching executable, data and catalogue')
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.report:
        run(args)
        focus(args)
        basic(args)
        rescue(args)
    report(args)


if __name__ == '__main__':
    main()
