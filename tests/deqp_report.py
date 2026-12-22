#!/usr/bin/env python3
"""Publish a checked dEQP snapshot without stopping or changing the workers."""

import argparse
from collections import Counter
from datetime import datetime
import gzip
import json
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

from gles_all_cross import BATCH, DRIVER_TIMING
from vk_output import valid_streams
from progress import ROOT, replace, snapshot, table
from regression_pause import gles_issue
from repair_status import BDA_PREFIX, DIRECTIONS, LAYOUT_PLAY_ERROR, LAYOUT_SELF_ERROR, current_verdict


END = "<!-- deqp-report-end -->"
REPORT = "reports/deqp-resumed.json"


class MovingJournal(ValueError):
    """A batch and its summary may have been published at different instants."""


def batch(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def verify_vk(folder, expected, outputs, issues):
    failures, playback, layouts = [], [], []
    counts, matches = Counter(), Counter()
    # Read the newest file in the active family first. Workers replace complete
    # files atomically. Avoid rescanning a growing suffix while checking old rows.
    families = expected["families"]
    for group in sorted(families, key=lambda key: key != expected["current"]):
        seen, indices, statuses = set(), set(), Counter()
        for path in sorted((folder / group).glob("*.json.gz"), reverse=True):
            for row in batch(path)["rows"]:
                name, index, status = row["case"], row["index"], row["status"]
                if not name.startswith(f"dEQP-VK.{group}.") or name in seen or index in indices:
                    raise ValueError(f"duplicate or unexpected Vulkan case {name}")
                seen.add(name)
                indices.add(index)
                statuses[status] += 1
                if status == "mtk_only":
                    if current_verdict(row) != "mtk_only":
                        raise ValueError(f"unverified MTK self-play {name}")
                    if "image_sha256" in row:
                        outputs["Vulkan_mtk_only_image_hashes"] += len(row["image_sha256"]["native"])
                    outputs["Vulkan_mtk_only_readbacks"] += row["readbacks"]
                    continue
                for side in DIRECTIONS:
                    if row.get(side, {}).get("match") is True:
                        matches[side] += 1
                if status == "no_readback":
                    if row["native"] != "Pass" or row.get("readbacks") or any(s in row for s in DIRECTIONS):
                        raise ValueError(f"inconsistent no-readback result {name}")
                    continue
                verdict = current_verdict(row)
                if verdict == "both":
                    if name.startswith(BDA_PREFIX) or "bda_placement" in row:
                        layout = row.get("bda_placement", {})
                        if (not name.startswith(BDA_PREFIX) or row.get("pvr_memory_tracking") != "page_guard"
                                or not isinstance(layout, dict)
                                or not all(type(layout.get(k)) is int and layout[k] > 0
                                           for k in ("allocations", "queries"))
                                or not re.fullmatch("[a-f0-9]{64}", layout.get("layout_sha256", ""))):
                            raise ValueError(f"unverified BDA placement {name}")
                        outputs["Vulkan_bda_placement_cases"] += 1
                    if "image_sha256" in row:
                        outputs["Vulkan_image_hashes"] += len(row["image_sha256"]["native"])
                    outputs["Vulkan"] += row["readbacks"]
                elif verdict == "driver_probe_vendor_record_error":
                    # Keep the diagnostic class without process addresses or paths.
                    error = row["pvr_to_mtk"]["error"]
                    keys = ("case", "index", "native_sha256", "status", "readbacks", "mtk_to_pvr")
                    item = {k: row[k] for k in keys}
                    item["pvr_to_mtk"] = ("pvr exit -11" if error.startswith("pvr exit -11 ")
                                          else "pvr exit 0 PVRCarbon|ERROR: Invalid address pointed to by pNext")
                    failures.append(item)
                elif verdict == "vendor_fd_play_unimplemented":
                    keys = ("case", "index", "status", "native_sha256", "readbacks", *DIRECTIONS, "vendor_self")
                    playback.append({k: row[k] for k in keys})
                elif verdict == "vendor_layout_play_unimplemented":
                    # The full per-direction hashes remain in the checkpoint. Only
                    # summarize controls after the readbacks and both errors agree.
                    layouts.append(dict(
                        index=index, case=name, native_sha256=row["native_sha256"],
                        mtk_recording_call=int(LAYOUT_PLAY_ERROR.fullmatch(row["mtk_to_pvr"]["error"])[1]),
                        vendor_recording_call=int(LAYOUT_SELF_ERROR.fullmatch(row["vendor_self"]["error"])[1]),
                    ))
                    if "descriptor_checks" in row:
                        layouts[-1]["shader"] = row["descriptor_checks"]["native"]
                    if "loader" in row["vendor_self"]:
                        layouts[-1]["vendor_loader"] = row["vendor_self"]["loader"]
                elif status == "pass":
                    raise ValueError(f"unverified Vulkan pass {name}")
                else:
                    issues.append({"case": name, "status": status})
        if statuses != Counter(families[group]["status"]) or len(seen) != families[group]["checked"]:
            raise MovingJournal(f"Vulkan {group} counts changed")
        counts.update(statuses)
    if counts != Counter(expected["status"]) or any(
        matches[s] != expected["directions"][s].get("pass", 0) for s in DIRECTIONS
    ):
        raise MovingJournal("Vulkan direction totals changed")
    return (sorted(failures, key=lambda item: item["index"]),
            sorted(playback, key=lambda item: item["index"]),
            sorted(layouts, key=lambda item: item["index"]))


def verify_gles(folder, expected, outputs, issues):
    seen, timing, counts, matches = set(), set(), Counter(), Counter()
    total = expected["results"]["total"]
    # Journal.save may append another case before Journal.progress. Only the
    # prefix already counted by the summary belongs to this report.
    for start in range(0, expected["attempted"], BATCH):
        rows = batch(folder / f"{start // BATCH + 1:08}.json.gz")
        for row in rows[:expected["attempted"] - start]:
            name, status = row["name"], row["cross"]
            if name in seen:
                raise ValueError(f"duplicate GLES case {name}")
            seen.add(name)
            counts[status] += 1
            for side in DIRECTIONS:
                if row[side + "_result"] == "Match":
                    matches[side] += 1
            if status == "DriverTiming":
                if name not in DRIVER_TIMING or row["reference"] != "ExcludedDriver":
                    raise ValueError(f"unexpected timing exclusion {name}")
                timing.add(name)
            elif status == "Both":
                ref = row.get("reference_sha256", "")
                keys = ("mtk_play_sha256", "mtk_live_sha256", "pvr_play_sha256")
                if (gles_issue(row) or not re.fullmatch("[0-9a-f]{64}", ref)
                        or any(row.get(k) != ref for k in keys)
                        or any(row[s + "_result"] != "Match" for s in DIRECTIONS)):
                    raise ValueError(f"unverified GLES pass {name}")
                if "image_sha256" in row:
                    stages = ("reference", "mtk_play", "mtk_live", "pvr_play")
                    n = row["images"] or len(row.get("typed_rectangles", []))
                    if not valid_streams(row["image_sha256"], stages, n):
                        raise ValueError(f"unverified GLES image digest {name}")
                    outputs["GLES_image_hashes"] += n
                if row["images"] > 0:
                    outputs["GLES_images"] += row["images"]
                else:
                    reads = row.get("reads", [])
                    size = sum(n for _, n in reads)
                    if size <= 0 or row.get("typed_sha256") != ref or reads != row.get("pvr_play_reads"):
                        raise ValueError(f"missing typed readback {name}")
                    outputs["GLES_typed_cases"] += 1
                    outputs["GLES_typed_bytes"] += size
            elif gles_issue(row):
                issues.append({"case": name, "status": status})
    if (counts != Counter(total["cross"]) or sorted(timing) != expected["driver_timing"]
            or any(matches[s] != total[s + "_result"].get("Match", 0) for s in DIRECTIONS)):
        raise MovingJournal("GLES counts changed")
    return sorted(timing)


def active_workers(scratch):
    """A PID file alone may describe zombies or a recycled process ID."""
    active = []
    scripts = ("vk_all", "gles_all", "vk_all_cross", "gles_all_cross")
    path = scratch / "pids"
    if path.is_file():
        for name, pid in zip(scripts, path.read_text().split()):
            if not pid.isdecimal():
                continue
            try:
                args = (Path("/proc") / pid / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if any(arg.endswith(f"/{name}.py".encode()) for arg in args):
                active.append(name)
    return active


def delta(report, previous):
    def difference(new, old):
        diff = {key: new[section][key] - old[section][key] for section, key in (
            ("native", "processed"), ("native", "pass"), ("cross", "checked"), ("cross", "both")
        )}
        diff["mtk_only"] = new["cross"].get("mtk_only", 0) - old["cross"].get("mtk_only", 0)
        diff["driver_crash"] = new["native"].get("driver_crash", 0) - old["native"].get("driver_crash", 0)
        return diff

    return {
        "since_utc": previous["updated_utc"],
        "totals": difference(report["totals"], previous["totals"]),
        "apis": {api: difference(row, previous["apis"][api]) for api, row in report["apis"].items()},
    }


def checked_report(scratch, previous=None):
    for attempt in range(5):
        state = snapshot(scratch)
        vk, gl = (state["workers"][k] for k in ("vk_cross", "gles_cross"))
        outputs, issues = Counter(), []
        try:
            failures, playback, layouts = verify_vk(scratch / "fullvk-cross/batches", vk, outputs, issues)
            timing = verify_gles(scratch / "fullgles-cross/batches", gl, outputs, issues)
            break
        except MovingJournal:
            if attempt == 4:
                raise
            time.sleep(0.15)
    report = {k: state[k] for k in ("updated_utc", "totals", "apis")}
    report.update(
        updated_taipei=datetime.fromisoformat(state["updated_utc"]).astimezone(ZoneInfo("Asia/Taipei")).isoformat(),
        snapshot_sources={k: v["updated_utc"] for k, v in state["workers"].items()},
        verified_outputs=outputs,
        native_driver_crashes=state["workers"]["vk"].get("driver_crashes", {}),
        vk_cross_status=vk["status"],
        gles_cross_status=gl["results"]["total"]["cross"],
        vendor_recording_failures=failures,
        vendor_playback_failures=playback,
        descriptor_playback_failures=layouts,
        driver_timing=timing,
        unresolved=issues,
        active_workers=active_workers(scratch),
        pause_requested=(scratch / "repair-request.json").exists(),
    )
    if previous:
        report["delta"] = delta(report, previous)
    return report


def render(report):
    timing = len(report["driver_timing"])
    lines = []
    for label, data in [*report["apis"].items(), ("合計", report["totals"])]:
        n, c = data["native"], data["cross"]
        lines.append([label, f"{n['processed']:,} / {n['eligible']:,}", n["pass"], n["fail"], n.get("driver_crash", 0),
                      c["checked"], c["both"], c["one_direction"], c.get("mtk_only", 0), c["no_reference"],
                      0 if label == "Vulkan" else timing, c["pending_native_pass"]])
    counts = table(["API", "原生已處理 / 符合條件", "原生 Pass", "原生 Fail", "原生驅動崩潰", "交叉已查",
                    "雙向相同", "僅單向", "僅 MTK 自播相同", "無可比讀回", "DriverTiming", "Pass 待驗"], lines)
    taipei = datetime.fromisoformat(report["updated_taipei"]).strftime("%Y-%m-%d %H:%M:%S")
    active = len(report["active_workers"])
    pause = "有暫停記號，請核對本輪檢查點。" if report["pause_requested"] else ""
    change = ""
    if "delta" in report:
        diff = report["delta"]["totals"]
        before = datetime.fromisoformat(report["delta"]["since_utc"]).astimezone(ZoneInfo("Asia/Taipei"))
        change = (f"相較台灣時間 {before:%Y-%m-%d %H:%M:%S} 的快照，原生已處理 {diff['processed']:+,} 例，"
                  f"原生驅動崩潰 {diff.get('driver_crash', 0):+,} 例，"
                  f"交叉已查 {diff['checked']:+,} 例，雙向相同 {diff['both']:+,} 例，"
                  f"僅 MTK 自播相同 {diff.get('mtk_only', 0):+,} 例。\n\n")
    outputs = report["verified_outputs"]
    vk_images = outputs.get("Vulkan_image_hashes", 0)
    mtk_images = outputs.get("Vulkan_mtk_only_image_hashes", 0)
    gl_images = outputs.get("GLES_image_hashes", 0)
    if vk_images or mtk_images or gl_images:
        change += (f"逐圖 SHA-256 已核對 Vulkan 雙向 {vk_images:,} 張、僅 MTK 自播 {mtk_images:,} 張，"
                   f"GLES 雙向 {gl_images:,} 張。每張圖只計一次，僅統計留有逐圖雜湊的案例。\n\n")
    errors = len(report["unresolved"])
    vendor = len(report["vendor_recording_failures"])
    playback = len(report["vendor_playback_failures"])
    layouts = len(report["descriptor_playback_failures"])
    layout_note = (f"另有 {layouts:,} 例原廠播放兩種錄檔都在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作。"
                   "MTK 播放兩份錄檔均與原生相同，僅列單向。" if layouts else "")
    loader_errors = sum("vendor_loader" in row for row in report["descriptor_playback_failures"])
    if loader_errors:
        layout_note += f"其中 {loader_errors:,} 例原廠自播與匯出另有重複範本指標的載入錯誤。"
    slow = report["totals"]["native"]["slow_skipped"]
    crashed = report["totals"]["native"].get("driver_crash", 0)
    crash_note = (f"Vulkan 有 {crashed} 例原生驅動崩潰（`DriverCrash`），已保留逐例證據。"
                  "這些測項未取得完整 QPA 結果，不計入 Pass、Fail、逾時或交叉錄放。" if crashed else "")
    placed = report["verified_outputs"].get("Vulkan_bda_placement_cases", 0)
    bda = (f"Vulkan 雙向相同的案例中，{placed:,} 例使用固定裝置位址配置，"
           "未驗證原廠播放器在任意位址下的相容性。" if placed else "")
    return (
        f"**dEQP 雙向回歸**　台灣時間 {taipei}（{report['updated_utc']}）的[檢查點]({REPORT})。"
        f"核對程序時有 {active}/4 個工作在執行。{pause}\n\n"
        f"## 全量進度\n\n{counts}\n\n{change}"
        f"Vulkan 有 {vendor} 例原廠錄製失敗、{playback} 例原廠播放未實作 `vkGetMemoryFdKHR`。"
        f"{layout_note}所有單向案例均保留 `cross_error` 及另一方向的讀回結果。"
        "「僅 MTK 自播相同」指原廠未實作該 Vulkan 呼叫或未記錄該類範本資料，MTK 錄製與自播的讀回均符合原生。這些案例計入已查，單獨列計。"
        f"{bda}{crash_note}"
        f"原生單次繪製逾 5 秒共 {slow} 例，未列入 Pass 或交叉檢查。"
        f"GLES 有 {timing} 例 `DriverTiming`，已列入交叉已查，未計入無讀回或雙向成功。"
        f"其他待查交叉問題共 {errors} 例。\n\n"
    )


def update(root, scratch, write=False):
    path = root / REPORT
    previous = json.loads(path.read_text()) if path.exists() else None
    report = checked_report(scratch, previous)
    text = render(report)
    if write:
        handoff = root / "handoff.md"
        original = handoff.read_bytes().decode("utf-8")
        line, _, tail = original.partition("\n")
        if not line.startswith("# "):
            raise ValueError("unrecognized handoff title")
        if END in tail:
            suffix = tail.split(END, 1)[1]
        else:
            # Migrate the old hand-written progress block once. Keep the
            # resume notes and later results outside the replaceable region.
            start = tail.index("Vulkan compute 的")
            history = tail.find("本次從 ", 0, start)
            suffix = "\n\n"
            if history >= 0:
                suffix += "### 前次暫停與恢復紀錄\n\n" + tail[history:start]
            suffix += tail[start:]
        path.parent.mkdir(exist_ok=True)
        replace(path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        replace(handoff, f"{line}\n\n{text}{END}{suffix}")
    return text


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--output-root", type=Path, default=ROOT)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    print(update(args.output_root, args.scratch, args.write), end="")
