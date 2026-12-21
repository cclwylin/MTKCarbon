#!/usr/bin/env python3
"""Read four published dEQP summaries without opening the workers' journals.

Print a Markdown snapshot by default. With --write, replace only the report
files in this checkout. The JSON embeds the exact data behind the tables.
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import vk_all

ROOT = Path(__file__).resolve().parents[1]
# Read cross results first, then each newer native summary. The workers publish
# independently by atomic replacement. No locks, retries or process signals.
FILES = {
    "vk_cross": "fullvk-cross/progress.json",
    "gles_cross": "fullgles-cross/summary.json",
    "vk": "fullvk/progress.json",
    "gles": "fullgles/summary.json",
}
API = ("Vulkan", "GLES")
CS = ("VK compute", "VK 名稱含 compute 或 cs", "GLES 3.1 compute")


def native(row):
    if "native" in row:
        counts = row["native"]
        total, seen, done, left = (
            row[k] for k in ("workloads", "entered", "completed", "unentered")
        )
    else:
        counts = row["statuses"]
        total, seen, done, left = (
            row[k] for k in ("catalog", "resolved", "complete_qpa", "pending")
        )
    timed_out = counts.get("SlowTimeout", 0)
    crashed = counts.get("DriverCrash", 0)
    if (
        sum(counts.values()) != seen
        or seen + left != total
        or done + counts.get("Interrupted", 0) + timed_out + crashed != seen
        or (crashed and "native" not in row)
    ):
        raise ValueError("inconsistent native counters")
    passed = counts.get("Pass", 0)
    skipped = counts.get("NotSupported", 0)
    failed = counts.get("Fail", 0)
    warnings = sum(n for key, n in counts.items() if key.endswith("Warning"))
    return {
        "eligible": total,
        "processed": seen,
        "complete_qpa": done,
        "pass": passed,
        "not_supported": skipped,
        "slow_skipped": timed_out,
        "driver_crash": crashed,
        "fail": failed,
        "warnings": warnings,
        "other": seen - passed - skipped - timed_out - crashed - failed - warnings,
        "pending": left,
    }


def cross(eligible, counts, both_key, no_data_key):
    attempted = sum(counts.values())
    if attempted > eligible:
        raise ValueError(
            "cross results exceed current native Pass count, check the input directories"
        )
    return {
        "checked": attempted,
        "both": counts.get(both_key, 0),
        "mtk_only": counts.get("mtk_only", 0) if both_key == "pass" else 0,
        "no_reference": counts.get(no_data_key, 0),
        "pending_native_pass": eligible - attempted,
    }


def snapshot(folder):
    sources = {k: json.loads((folder / path).read_bytes()) for k, path in FILES.items()}
    vk, gl = sources["vk"], sources["gles"]
    vc, gc = sources["vk_cross"], sources["gles_cross"]
    summaries = {}
    for label, source, size, group, checks, counts, forward, reverse, ok in [
        (
            "Vulkan",
            vk,
            vk["catalogue"],
            vk["all"],
            vc,
            vc["status"],
            vc["directions"]["pvr_to_mtk"],
            vc["directions"]["mtk_to_pvr"],
            "pass",
        ),
        (
            "GLES",
            gl,
            gl["installed"],
            gl["total"],
            gc,
            gc["results"]["total"]["cross"],
            gc["results"]["total"]["pvr_to_mtk_result"],
            gc["results"]["total"]["mtk_to_pvr_result"],
            "Match",
        ),
    ]:
        n = native(group)
        if label == "Vulkan":
            vk_all.validate_driver_crashes(vk.get("driver_crashes", {}), n["driver_crash"])
        excluded = sum(source["excluded"].values())
        if size != excluded + n["eligible"]:
            raise ValueError(f"{label} catalogue does not balance")
        n.update(catalogue=size, excluded=excluded)
        c = (
            cross(n["pass"], counts, "pass", "no_readback")
            if label == "Vulkan"
            else cross(n["pass"], counts, "Both", "NoReference")
        )
        if c["checked"] != checks.get("checked", checks.get("attempted")):
            raise ValueError(f"{label} cross totals do not balance")
        if checks["native_pass"] != c["checked"] + checks["pending"]:
            raise ValueError(f"{label} worker backlog does not balance")
        fwd, rev = forward.get(ok, 0), reverse.get(ok, 0)
        one = fwd + rev - 2 * c["both"]
        neither = c["checked"] - c["both"] - one - c["mtk_only"]
        if min(fwd, rev) < c["both"] or neither < c["no_reference"]:
            raise ValueError(f"{label} inconsistent directional matches")
        c.update(
            pvr_to_mtk=fwd,
            mtk_to_pvr=rev,
            one_direction=one,
            neither=neither,
            worker_pending=checks["pending"],
            new_native_pass=n["pass"] - checks["native_pass"],
        )
        summaries[label] = {"native": n, "cross": c}
    subsets = {}
    for label, row, counts in [
        (CS[0], vk["compute"], vc["families"]["compute"]["status"]),
        (CS[1], vk["cs_by_name"], vc["cs_by_name"]),
        (CS[2], gl["compute"], gc["results"].get("compute", {}).get("cross", {})),
    ]:
        n = native(row)
        c = (
            cross(n["pass"], counts, "Both", "NoReference")
            if label == CS[2]
            else cross(n["pass"], counts, "pass", "no_readback")
        )
        subsets[label] = {"native": n, "cross": c, "cross_status": counts}
    return {
        "updated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "totals": {
            section: {
                key: sum(summaries[api][section][key] for api in API)
                for key in summaries[API[0]][section]
            }
            for section in ("native", "cross")
        },
        "apis": summaries,
        "compute": subsets,
        "workers": sources,
    }


def table(headers, rows):
    def line(items):
        values = [f"{x:,}" if isinstance(x, int) else x for x in items]
        return "| " + " | ".join(values) + " |"

    return "\n".join(
        [line(headers), line(["---"] + ["---:"] * (len(headers) - 1)), *map(line, rows)]
    )


def stats(counts):
    return "、".join(f"`{key}` {n:,}" for key, n in sorted(counts.items()) if n) or "無"


def markdown(report):
    workers, apis, cs = report["workers"], report["apis"], report["compute"]
    vc, gc = workers["vk_cross"], workers["gles_cross"]
    gt = gc["results"]["total"]
    diag = vc["vendor_binary_diagnostic_cases"]
    groups = [
        (
            [
                "目錄",
                "排除",
                "符合條件",
                "已處理",
                "Pass",
                "不支援",
                "單次繪製逾 5 秒",
                "原生驅動崩潰",
                "Fail",
                "警告",
                "其他",
                "待處理",
            ],
            "native",
            [
                "catalogue",
                "excluded",
                "eligible",
                "processed",
                "pass",
                "not_supported",
                "slow_skipped",
                "driver_crash",
                "fail",
                "warnings",
                "other",
                "pending",
            ],
        ),
        (
            [
                "已檢查",
                "PVR → MTK",
                "MTK → PVR",
                "雙向相同",
                "僅單向",
                "僅 MTK 自播相同",
                "皆未驗證相同",
                "其中無參考值",
                "Pass 待驗",
            ],
            "cross",
            [
                "checked",
                "pvr_to_mtk",
                "mtk_to_pvr",
                "both",
                "one_direction",
                "mtk_only",
                "neither",
                "no_reference",
                "pending_native_pass",
            ],
        ),
    ]

    def totals(index):
        labels, category, keys = groups[index]
        def summary(label, entry):
            # Older snapshots predate these separate categories.
            values = {"mtk_only": 0, "driver_crash": 0, **entry[category]}
            return [label, *(values[k] for k in keys)]

        rows = [summary(name, apis[name]) for name in API]
        rows.append(summary("合計", report["totals"]))
        return table(["API", *labels], rows)

    def cs_row(label):
        n, c = cs[label]["native"], cs[label]["cross"]
        return [
            label,
            n["eligible"],
            n["processed"],
            n["pass"],
            n["not_supported"],
            n["slow_skipped"],
            n["pending"],
            c["checked"],
            c["both"],
            c.get("mtk_only", 0),
            c["no_reference"],
            c["pending_native_pass"],
        ]

    rows = [cs_row(k) for k in CS]
    gl_compute = gc["results"].get("compute", {})
    stamps = "\n".join(f"- `{path}`　{workers[k]['updated_utc']}" for k, path in FILES.items())
    return f"""# dEQP 原生執行與雙向錄放進度

快照時間為 **{report["updated_utc"]}**。下列數字只取自本輪四個工作的已發布摘要，單位為測項。單獨回歸測試的成績不重複計入。[完整資料與各工作摘要](progress.json)

## 原生測試

{totals(0)}

原始目錄依測項名稱排除不在本輪範圍的項目。符合條件的測項中，已處理與待處理相加即為總數。「不支援」只計原生 `NotSupported`，不列入 Pass。「其他」包含中斷等狀態。待處理含尚未執行或尚無最終紀錄的測項，GLES 其中有 {workers["gles"]["awaiting_retry"]:,} 項等待重試。

「單次繪製逾 5 秒」只計 Mesa 執行單次繪製超過 5 秒而被中止的原生測項（`SlowTimeout`）。這些測項列為已處理並略過，不計為 Pass、Fail 或完整 QPA 結果，也不進入交叉錄放。整個測項的耗時不影響這項判定。

「原生驅動崩潰」只計已核對崩潰證據的 Vulkan 測項（`DriverCrash`）。這些測項列為已處理，未取得完整 QPA 結果，不計入 Pass、Fail、逾時或交叉錄放。逐例證據見 JSON 的 `workers.vk.driver_crashes`。

- Vulkan 排除項目為 {stats(workers["vk"]["excluded"])}。
- GLES 排除項目為 {stats(workers["gles"]["excluded"])}。
- Vulkan 原生結果為 {stats(workers["vk"]["all"]["native"])}。
- GLES 原生結果為 {stats(workers["gles"]["total"]["statuses"])}。

## 交叉錄放

{totals(1)}

原生 Pass 才進入交叉測試。方向欄代表該方向的讀回與原生資料逐位元相同，兩欄都包含雙向成功的測項。雙向相同、僅單向、僅 MTK 自播相同、皆未驗證相同四欄互斥。遇原廠未實作的 Vulkan 呼叫，MTK 錄製與自播讀回均符合原生才列入「僅 MTK 自播相同」。無可比較的參考值不算成功。技術錯誤與資料差異分開列於下方。

Pass 待驗採最新原生 Pass 減去交叉工作已檢查數。交叉工作上次取得原生清單時，Vulkan 尚有 {vc["pending"]:,} 項、GLES 尚有 {gc["pending"]:,} 項待驗。之後原生摘要分別新增 {apis["Vulkan"]["cross"]["new_native_pass"]:,} 和 {apis["GLES"]["cross"]["new_native_pass"]:,} 項 Pass。

## 計算著色器（CS）

{table(["範圍", "符合條件", "已處理", "Pass", "不支援", "單次繪製逾 5 秒", "原生待處理", "交叉已查", "雙向相同", "僅 MTK 自播相同", "無參考值", "Pass 待驗"], rows)}

Vulkan 第一列只取 `dEQP-VK.compute.*`，第二列依名稱比對完整的 `compute` 或 `cs` 分段，包含第一列。GLES 只取 `dEQP-GLES31.functional.compute.*`。各列已包含於上方整體統計，不能再加總。

- VK compute 交叉結果為 {stats(cs[CS[0]]["cross_status"])}。
- VK 名稱比對組交叉結果為 {stats(cs[CS[1]]["cross_status"])}。
- GLES compute 交叉結果為 {stats(cs[CS[2]]["cross_status"])}。PVR → MTK 為 {stats(gl_compute.get("pvr_to_mtk_result", {}))}。MTK → PVR 為 {stats(gl_compute.get("mtk_to_pvr_result", {}))}。

## 錯誤與診斷

- Vulkan 交叉分類為 {stats(vc["status"])}。PVR → MTK 為 {stats(vc["directions"]["pvr_to_mtk"])}。MTK → PVR 為 {stats(vc["directions"]["mtk_to_pvr"])}。無讀回等提前終止的測項可能沒有方向結果。
- Vulkan 的原廠二進位著色器診斷涉及 {sum(diag.values()):,} 項，其中 {stats(diag)}。PVRCarbon 解析 Mesa 的 `BINARY_EXT` 時可能回報 `Invalid SPIRV format`。這些項目須另以原廠錄檔自行播放，確認同樣的診斷與讀回，並通過兩個交叉方向才計入雙向相同。診斷項目已計入前表。
- GLES 參考資料為 {stats(gt["reference"])}。交叉分類為 {stats(gt["cross"])}。
- `DriverTiming` 是原生已通過的驅動效能測項，列入已檢查與皆未驗證相同。這些測項依耗時校準工作量，不列入雙向通過或無讀回。排除數量為 {gt["cross"].get("DriverTiming", 0):,}，逐項名稱記在 JSON 的 `workers.gles_cross.driver_timing`。
- GLES 錄製程序的原廠結果為 {stats(gt["pvr_record"])}，MTK 結果為 {stats(gt["mtk_record"])}。
- GLES PVR → MTK 為 {stats(gt["pvr_to_mtk_result"])}。MTK → PVR 為 {stats(gt["mtk_to_pvr_result"])}。`WrongLength` 表示讀回長度不同，`Mismatch` 表示內容不同。缺少讀回、錄製或播放失敗都不算相同。不同階段可能涉及同一測項。

## 更新

在專案根目錄執行 `python3 tests/progress.py --scratch ../scratch --write` 重新產生兩份報告。省略 `--write` 只在終端顯示。腳本不控制工作程序，也不讀寫執行中的批次。四份來源各自發布，以下為各自的 UTC 更新時間。

{stamps}
"""


def replace(path, text):
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    Path(tmp.name).replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, default=ROOT.parent / "scratch")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    report = snapshot(args.scratch)
    text = markdown(report)
    if args.write:
        replace(
            ROOT / "reports/progress.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        )
        replace(ROOT / "reports/progress.md", text)
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
