#!/usr/bin/env python3
"""Sample up to 64 untested cases per dEQP-GLES group on software EGL."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
from html import unescape
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from gles_coverage import DISPLAY, ROOT, VERSIONS, command, digest, environment, roster, setup_job

REV = "5a753600d05655bbd0284675ef50f7ed062106a7"
FLAGS = ["--deqp-caselist-file=run.list", "--deqp-log-images=disable",
         "--deqp-log-shader-sources=disable", "--deqp-shadercache=disable",
         "--deqp-log-flush=enable", "--deqp-log-filename=run.qpa"]
LIMITS = (2, 4, 3, 3, 12, 4)


def select(groups, baseline):
    seen = {r["name"] for r in baseline["cases"]}
    if len(seen) != baseline["totals"]["attempted"] or seen - set().union(*groups.values()):
        raise ValueError("invalid baseline")
    selected = {}
    for group, cases in groups.items():
        new = [(i, name) for i, name in enumerate(cases) if name not in seen]
        n = min(64, len(new))
        chosen = [new[(2 * i + 1) * len(new) // (2 * n)] for i in range(n)]
        selected[group] = [chosen[::4], [row for i, row in enumerate(chosen) if i % 4]]
    return seen, selected


def parse(qpa, names, cause):
    result = {}
    if not qpa.is_file():
        return result
    text = qpa.read_text(errors="replace")
    if text and ("#sessionInfo releaseName " + REV not in text
                 or '#sessionInfo renderer "llvmpipe' not in text):
        raise ValueError("expected pinned CTS on llvmpipe")
    for chunk in text.split("#beginTestCaseResult ")[1:]:
        name = chunk.splitlines()[0]
        if name not in names or name in result:
            raise ValueError("unexpected case " + name)
        match = re.search(r'<Result StatusCode="([^"]+)">(.*?)</Result>', chunk, re.DOTALL)
        if match and "#endTestCaseResult" in chunk:
            status, reason = match.groups()
            result[name] = [status, "" if status == "Pass" else " ".join(reason.split())[:240]]
        else:
            result[name] = ["Interrupted", cause or "incomplete QPA"]
    return result


def run(args, group, wave, chosen):
    output = args.out / f"{group}-{wave}.json"
    if not chosen or output.exists():
        return
    env = environment()
    env.update(MESA_SHADER_CACHE_DIR=str(args.out / "cache"), MESA_SHADER_CACHE_MAX_SIZE="32M")
    with tempfile.TemporaryDirectory(dir=args.out) as d:
        work = Path(d)
        setup_job(args.suite, work)
        names = [name for _, name in chosen]
        (work / "run.list").write_text("\n".join(names) + "\n")
        cmd = ["prlimit", "--as=1610612736", "--fsize=33554432", "--core=0", "--",
               command(args.suite, names[0])[0], *FLAGS, *DISPLAY]
        started = time.monotonic()
        cause = ""
        try:
            proc = subprocess.run(cmd, cwd=work, env=env, timeout=LIMITS[wave],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
            if proc.returncode:
                cause = f"exit {proc.returncode}"
        except subprocess.TimeoutExpired:
            cause = "timeout"
        elapsed = round(time.monotonic() - started, 3)
        results = parse(work / "run.qpa", set(names), cause)
        if not cause and len(results) != len(chosen):
            raise ValueError("missing QPA cases " + group)
        rows = [[i, name, *results.get(name, ["NotReached", cause])] for i, name in chosen]
    temp = output.with_suffix(".tmp")
    temp.write_text(json.dumps(dict(elapsed=elapsed, cause=cause, rows=rows)))
    temp.replace(output)
    print(group, wave, elapsed, cause, dict(Counter(r[2] for r in rows)), flush=True)


def dispatch(args, requests):
    if args.report:
        return
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run, args, *request) for request in requests]
        for job in jobs:
            job.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path, help="module directory from get_gles_suite.py")
    parser.add_argument("out", type=Path, help="working directory; existing batches are reused")
    parser.add_argument("--report", action="store_true", help="read completed batches only")
    args = parser.parse_args()
    args.suite, args.out = args.suite.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    baseline = json.loads((ROOT / "reports/gles-coverage.json").read_text())
    for v in VERSIONS:
        if digest(args.suite / f"gles{v}" / f"deqp-gles{v}") != baseline["binary_sha256"][v]:
            raise ValueError("GLES binary mismatch")
    groups = roster(args.suite)
    seen, selected = select(groups, baseline)
    dispatch(args, ((group, wave, batches[wave]) for wave in (0, 1)
                    for group, batches in selected.items()))

    # Only give another batch to cases for which the first process never
    # emitted a start marker. Keep the outcomes of all entered cases.
    for group, batches in selected.items():
        missing = sorted((i, name) for wave, chosen in enumerate(batches)
                         for i, name, status, _ in load(args, group, wave, chosen)["rows"]
                         if status == "NotReached")
        batches.extend([missing[::2], missing[1::2]])
    dispatch(args, ((group, wave, batches[wave]) for wave in (2, 3)
                    for group, batches in selected.items()))

    # Slow groups may have timed out before the first complete result.
    # Allow a single unentered case a longer time without changing the sample.
    for group, batches in selected.items():
        outcomes = {}
        for wave, chosen in enumerate(batches):
            for i, name, status, _ in load(args, group, wave, chosen)["rows"]:
                outcomes[i] = name, status
        missing = sorted((i, name) for i, (name, status) in outcomes.items()
                         if status == "NotReached")
        stalled = all(status in ("Interrupted", "NotReached") for _, status in outcomes.values())
        batches.append(missing[:1] if stalled else [])
    dispatch(args, ((group, 4, batches[4]) for group, batches in selected.items()))

    isolated = {}
    for group, batches in selected.items():
        # Confirm one case independently when a batch ended abnormally and
        # no case in this sample passed with a clean process exit.
        candidates = []
        for wave, chosen in enumerate(batches):
            batch = load(args, group, wave, chosen)
            passed = [(i, name) for i, name, status, _ in batch["rows"] if status == "Pass"]
            if passed and not batch["cause"]:
                break
            candidates.extend(passed)
        else:
            if candidates:
                isolated[group] = [min(candidates)]
    dispatch(args, ((group, 5, chosen) for group, chosen in isolated.items()))
    report(args, baseline, groups, seen, selected, isolated)


def load(args, group, wave, chosen):
    if not chosen:
        return {"rows": []}
    path = args.out / f"{group}-{wave}.json"
    batch = json.loads(path.read_text())
    if [(i, name) for i, name, _, _ in batch["rows"]] != chosen:
        raise ValueError(f"selection changed for {path}, use a new directory")
    return batch


def report(args, baseline, groups, seen, selected, isolated):
    previous = {row["name"] for row in baseline["cases"] if row["native"] == "Pass"}
    table = []
    totals, exits, modules = Counter(), Counter(), {}
    samples, positives, added, negative = [], [], [], []
    confirmations = 0
    path = args.out / "gles-screen.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(("group", "index_0", "name", "native", "qpa", "detail",
                         "batch_0", "batch_exit", "initial_batch_exit",
                         "isolated_qpa", "isolated_exit", "isolated_detail"))
        for group, names in groups.items():
            rows = {}
            for wave, chosen in enumerate(selected[group]):
                if not chosen:
                    continue
                batch = load(args, group, wave, chosen)
                cause = batch["cause"] or "exit 0"
                exits[cause] += 1
                for index, name, status, detail in batch["rows"]:
                    if name in seen or name != names[index]:
                        raise ValueError("duplicate or mismatched case " + name)
                    if index in rows and rows[index][1] != "NotReached":
                        raise ValueError("case already entered " + name)
                    first = rows[index][-1] if index in rows else cause
                    rows[index] = (name, status, detail, wave, cause, first)
            retry = {}
            if group in isolated:
                check = load(args, group, 5, isolated[group])
                index, _, status, detail = check["rows"][0]
                retry[index] = (status, check["cause"] or "exit 0", unescape(detail))
            count = Counter()
            for index, (name, status, detail, wave, cause, first) in sorted(rows.items()):
                native = "PassAbnormalExit" if status == "Pass" and cause != "exit 0" else status
                check = retry.get(index, ("", "", ""))
                if check[:2] == ("Pass", "exit 0"):
                    confirmations += 1
                    native = "Pass"
                count[native] += 1
                writer.writerow((group, index, name, native, status, unescape(detail),
                                 wave, cause, first, *check))
            if rows:
                samples.append(group)
            if count["Pass"]:
                positives.append(group)
                if previous.isdisjoint(names):
                    added.append(group)
            elif previous.isdisjoint(names):
                negative.append(group)
            totals.update(count)
            module = group.split(".")[0]
            modules.setdefault(module, Counter()).update(count)
            other = sum(count.values()) - sum(count[k] for k in
                    ("Pass", "PassAbnormalExit", "Fail", "NotSupported", "Interrupted", "NotReached"))
            table.append(f"| {group} | {len(names):,} | {len(seen.intersection(names))} | "
                         f"{len(rows)} | {count['Pass']} | {count['PassAbnormalExit']} | "
                         f"{count['Fail']} | {count['NotSupported']} | {other} | "
                         f"{count['Interrupted']} | {count['NotReached']} |")
    total = sum(totals.values())
    complete = total - totals["Interrupted"] - totals["NotReached"]
    summary = [
        f"| {module} | {sum(c.values()):,} | {sum(c.values())-c['Interrupted']-c['NotReached']:,}"
        f" | {c['Pass']:,} | {c['PassAbnormalExit']:,} | {c['NotSupported']:,} | {c['Fail']:,} |"
        for module, c in (*modules.items(), ("合計", totals))
    ]
    lines = [
        "# dEQP GLES 原生追加抽測",
        "",
        f"依照[第一輪分組](gles-coverage.md)檢查 {len(groups)} 組，"
        f"先排除第一輪已嘗試的 {len(seen):,} 個名稱。"
        f"在仍有未測案例的 {len(samples)} 組中，另外選出 {total:,} 個名稱，"
        f"取得 {complete:,} 筆完整 QPA 結果。其餘 {len(groups)-len(samples)} 組已無新名稱。",
        "",
        f"本輪有 {totals['Pass']:,} 個案例通過且程序正常退出，分布於 {len(positives)} 組。"
        f"其中 {len(added)} 組在第一輪的相同尺寸下沒有通過案例。"
        f"兩輪合計 {len(previous)+totals['Pass']:,} 個不同案例在 "
        f"{len(groups)-len(negative)} 組中通過。此處只統計原生 160×90 測試，"
        "不包含其他尺寸的重測。沒有執行錄製、回放或影像比對。",
        "",
        "| 模組 | 新選取 | 完整 QPA | Pass | 僅 QPA Pass | NotSupported | Fail |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        *summary,
        "",
        "本輪所有狀態為 " + "、".join(f"`{k}` {v:,}" for k, v in sorted(totals.items())) + "。",
        "批次程序結束狀態為 " + "、".join(f"`{k}` {v}" for k, v in sorted(exits.items())) + "。",
        "",
        "只在 QPA 回報 Pass 且程序以 0 退出時計為通過。"
        f"批次中有 {totals['Pass']-confirmations:,} 個案例符合此條件。"
        "若整組沒有符合條件的案例，但有程序異常結束前取得的 QPA Pass，"
        "就依目錄順序選第一個這類案例，獨立執行一次，限時 4 秒。"
        f"共獨立重試 {len(isolated)} 例，其中 {confirmations} 例通過，已計入表中的 Pass。"
        "每一案例只計一次。獨立重試的程序結果另列在 CSV，不列入批次程序統計。",
        "",
        "「僅 QPA Pass」表示該例回報 Pass，但所在程序逾時或以非零值退出，"
        "且沒有獨立通過的結果。這些結果在 CSV 標為 `PassAbnormalExit`。"
        "中斷表示有 QPA 開始標記但沒有完整結果。無開始標記表示尚未觀察到執行。"
        "其他完整結果的分類詳見逐例清單。",
        "",
        "## 分組",
        "",
        "第一輪沒有通過案例而本輪有通過案例的組為 " + ("、".join(f"`{g}`" for g in added) or "無") + "。",
        "",
        "兩輪均未觀察到通過案例的組為 " + ("、".join(f"`{g}`" for g in negative) or "無") +
        "。抽測無法判定未執行的案例是否支援。",
        "",
        "表中「首輪」表示已排除的案例數。其後各欄只統計本輪。",
        "",
        "| 群組 | 目錄 | 首輪 | 新選取 | Pass | 僅 QPA Pass | Fail | NotSupported | 其他完整結果 | 中斷 | 無開始標記 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        *table,
        "",
        "## 重現方式",
        "",
        "採用 Mesa llvmpipe、surfaceless EGL、160×90 pbuffer、RGBA8888 D24 S8。"
        "兩個工作程序各用 `LP_NUM_THREADS=1`，每個程序虛擬記憶體上限 1.5 GiB，"
        "單檔上限 32 MiB。關閉 core dump、影像與著色器原始碼日誌。",
        "",
        "使用與[原生基線](gles-coverage.json)相同的三個執行檔，"
        f"修訂版為 `{REV}`，執行前核對 SHA-256。從各組尚未測試的目錄中，"
        "按順序等分後取每段中點，至多選 64 個，較少時全部選入。"
        "先取每四個中的首個，限時 2 秒。其餘一批限時 4 秒。"
        "將兩批沒有開始標記的案例依目錄順序交替分為兩批，各限時 3 秒。"
        "若前四批都沒有完整結果，從仍無開始標記的案例中選目錄順序最早的一個，"
        "單獨給予 12 秒。批次不重跑已有開始標記的案例。不同機器及負載可能改變完成數。",
        "",
        "[逐例 CSV.gz](gles-screen.csv.gz) 每個新選取的案例只有一列。"
        "`index_0` 是原始群組中從零起算的索引。`native` 是本輪分類，"
        "`qpa` 在沒有完整狀態時以 Interrupted 或 NotReached 標示。"
        "`batch_0` 與 `batch_exit` 是最後一次提交的批次編號與結束狀態，"
        "`initial_batch_exit` 保留第一次提交的程序結果。獨立重試若有執行，結果列在 `isolated_*` 欄。",
        "",
        "在專案根目錄執行下列指令。需要 Linux、Python 3、util-linux 的 prlimit "
        "及 Mesa EGL、GLESv2。使用新的輸出目錄，若已有符合的模組目錄可省略下載。",
        "",
        "```bash",
        'python3 tests/get_gles_suite.py "$SUITE"',
        'python3 tests/gles_screen.py "$SUITE" "$WORK"',
        "```",
    ]
    (args.out / "gles-screen.md").write_text("\n".join(lines) + "\n")
    print("native", totals, "groups", len(positives), "new", len(added))


if __name__ == "__main__":
    main()
