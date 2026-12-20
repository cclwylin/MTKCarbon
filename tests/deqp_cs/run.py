#!/usr/bin/env python3
"""Cross-play one stock Vulkan CTS batch with a host invalidation observer.

Usage after make: python3 tests/deqp_cs/run.py /path/deqp-vk /opt/PVRCarbon new-results
"""

import argparse
import csv
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
import full
import full_stream

REV = "c9056165c920332b4a208142a567b50b7fe3ed51"
ROSTER = "ca700dab37e4065aea8aec36cfab7999ae8c2c143edd65d67ff2132ea8e3a493"
CASES = HERE / "cases.txt"
LIVE = ("native", "pvr", "mtk")
ALL = (*LIVE, "mtkplay", "pvrplay")
LAYER = "VK_LAYER_MTK_compute_observer"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, where):
    if not ok:
        raise ValueError(str(where))


def test_names():
    names = CASES.read_text().splitlines()
    require(len(names) == len(set(names)) == 1000 and digest(CASES.read_bytes()) == ROSTER, CASES)
    return names


def invoke(args, label, cmd, **extra):
    print(label, flush=True)
    out = args.out
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("MTK_", "PVRCARBON_", "VK_INSTANCE_LAYERS", "VK_LAYER_", "VK_ADD_LAYER_")
        )
    }
    env.update(
        LP_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        VK_LAYER_PATH=str(out / "observer"),
        VK_INSTANCE_LAYERS=LAYER,
        MTK_CS_READBACK=str(out / (label + ".raw")),
    )
    if label in (*LIVE, "screen"):
        env["MTK_CS_OFFSETS"] = str(out / (label + ".idx"))
    env.update({k: str(v) for k, v in extra.items()})
    with (out / (label + ".log")).open("xb") as log:
        process = subprocess.run(
            cmd,
            cwd=out,
            env=env,
            check=label != "screen",
            timeout=1500,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return process.returncode


def setup(args):
    out = args.out
    obs = out / "observer"
    out.mkdir(parents=True)
    obs.mkdir()
    (obs / "observe.json").write_bytes((HERE / "observe.json").read_bytes())
    subprocess.run(
        [
            os.environ.get("CXX", "g++"),
            "-std=c++17",
            "-fPIC",
            "-shared",
            "-Wl,-Bsymbolic",
            *(["-DMTK_CS_AMBER"] if args.amber else []),
            HERE / "observe.cpp",
            "-o",
            obs / "libcscheck.so",
        ],
        check=True,
    )
    data = args.data.resolve() if args.data else args.deqp.parent / "vulkan"
    if data.is_dir():
        (out / "vulkan").symlink_to(data, target_is_directory=True)


def roster(path):
    names = path.read_text().splitlines()
    require(
        0 < len(names) <= 10000 and len(names) == len(set(names)),
        "need 1..10000 distinct CTS cases",
    )
    require(
        all(re.fullmatch(r"dEQP-VK[.][A-Za-z0-9_+.:-]+", name) for name in names),
        "expected fully qualified dEQP-VK names without wildcards",
    )
    return names


def preflight(args, source):
    """Filter only native non-pass/no-readback cases, never cross-play failures."""
    out = args.out
    requested = roster(source)
    status_code = invoke(
        args,
        "screen",
        [
            args.deqp,
            "--deqp-caselist-file=" + str(source),
            "--deqp-log-filename=" + str(out / "screen.qpa"),
        ],
    )
    return screen_result(args, requested, status_code)


def screen_result(args, requested, status_code):
    out = args.out
    # OpSource tests deliberately emit invalid UTF-8 in shader diagnostics.
    # QPA status and case names are ASCII. Readbacks are always raw bytes.
    qpa = (out / "screen.qpa").read_text(errors="replace")
    names = re.findall(r"^#beginTestCaseResult (\S+)", qpa, re.MULTILINE)
    statuses = re.findall(r'<Result StatusCode="([^"]+)">([^<]*)</Result>', qpa)
    complete = (
        "#endSession" in qpa
        and "#sessionInfo releaseName " + REV in qpa
        and sorted(names) == sorted(requested)
        and len(names) == len(statuses)
    )
    # dEQP can stop on missing resources. Preserve every observed native
    # failure and mark any unstarted test without treating it as unsupported.
    if not complete:
        seen = dict(zip(names, statuses, strict=False))
        with (out / "deqp-cs-screen.csv").open("w", newline="") as target:
            writer = csv.writer(target, lineterminator="\n")
            writer.writerow(["case", "status", "classification", "reason", "ranges"])
            for name in requested:
                status, reason = seen.get(name, ("NotRun", "batch incomplete"))
                writer.writerow([name, status, "INCOMPLETE", reason, ""])
        raise ValueError(f"incomplete native screen, exit {status_code}, see screen.log")
    counts = read_counts(out, "screen", names)
    selected = []
    with (out / "deqp-cs-screen.csv").open("w", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(["case", "status", "classification", "reason", "ranges"])
        for name, (status, reason), n in zip(names, statuses, counts, strict=True):
            if status == "Pass" and n:
                category = "ELIGIBLE"
                selected.append(name)
            elif status == "Pass":
                category = "NO_READBACK"
            elif status == "NotSupported":
                category = "SKIP"
            else:
                category = "NATIVE_FAILURE"
            writer.writerow([name, status, category, reason, n])
    require(selected or args.screen_only, "no passing cases with host-visible range readbacks")
    (out / "selected.txt").write_text("\n".join(selected) + "\n")
    return out / "selected.txt"


def run(args, cases, names):
    out = args.out
    obs = out / "observer"
    for label in LIVE:
        cmd = [
            args.deqp,
            "--deqp-caselist-file=" + str(cases),
            "--deqp-log-filename=" + str(out / (label + ".qpa")),
        ]
        settings = {}
        if label == "pvr":
            settings.update(
                VK_LAYER_PATH=f"{args.pvr}/Recorder/Vk/Linux_x86_64:{obs}",
                VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon:" + LAYER,
                PVRCARBON_filename=out / "pvr.pvrcbn",
                PVRCARBON_frame_grab_enable="false",
                PVRCARBON_memory_tracking_mode="compare",
                # Keep native VkPhysicalDeviceLimits for per-dispatch record strides.
                PVRCARBON_align_recommended="false",
            )
        if label == "mtk":
            settings.update(
                VK_LAYER_PATH=f"{ROOT}/native:{obs}",
                VK_INSTANCE_LAYERS="VK_LAYER_MTK_full:" + LAYER,
                MTK_FULL_LOG=out / "events",
            )
        invoke(args, label, cmd, **settings)
        live_counts(out, label, names)
    full.write(out / "mtk.pvrcbn", out / "events")
    invoke(
        args,
        "pvrplay",
        [args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen", out / "mtk.pvrcbn"],
    )
    calls, data = full_stream.prepare(out / "pvr.pvrcbn", out)
    invoke(args, "mtkplay", [ROOT / "native/mtk-full", calls, data, "--offscreen"])


def live_counts(out, label, names):
    """Attribute range groups to test cases using actual progress log positions."""
    qpa = (out / (label + ".qpa")).read_text(errors="replace")
    checks = re.findall(r"^#beginTestCaseResult (\S+)", qpa, re.MULTILINE)
    results = re.findall(r'<Result StatusCode="([^"]+)"', qpa)
    require(
        checks == names
        and results == ["Pass"] * len(names)
        and "#endSession" in qpa
        and "#sessionInfo releaseName " + REV in qpa,
        label + " QPA order, version or status",
    )
    counts = read_counts(out, label, names)
    require(all(counts), label + " missing reads")
    return counts


def read_counts(out, label, names):
    log = (out / (label + ".log")).read_bytes()
    headings = list(re.finditer(rb"Test case '([^']+)'\.\.", log))
    require([m[1].decode() for m in headings] == names, label + " log order")
    positions = [m.end() for m in headings]
    counts = [0] * len(names)
    previous = 0
    path = out / (label + ".idx")
    for line in path.read_text().splitlines() if path.exists() else ():
        pos, n = map(int, line.split())
        index = bisect_right(positions, pos) - 1
        require(
            0 <= index < len(names) and previous <= pos <= len(log) and n > 0,
            label + " range index",
        )
        previous = pos
        counts[index] += n
    return counts


def groups(path, counts):
    """Remove length prefixes but preserve every individual range boundary."""
    raw = path.read_bytes()
    pos = 0
    data = []
    for n in counts:
        result = []
        for _ in range(n):
            size = struct.unpack_from("<Q", raw, pos)[0]
            pos += 8
            require(0 < size <= len(raw) - pos, path)
            result.append(raw[pos : pos + size])
            pos += size
        data.append(result)
    require(pos == len(raw), path)
    return data


def report(out, cases=CASES):
    names = test_names() if cases == CASES else roster(cases)
    counts = live_counts(out, "native", names)
    for label in LIVE[1:]:
        require(live_counts(out, label, names) == counts, label + " readback counts")
    vendor = (out / "pvrplay.log").read_text(errors="replace")
    require(
        "File loading has finished (0 errors" in vendor
        and "PVRCarbon|Finished" in vendor
        and "PVRCarbon|ERROR:" not in vendor,
        "vendor player",
    )
    require("MTKCarbon: replayed" in (out / "mtkplay.log").read_text(), "native player")
    streams = {k: groups(out / (k + ".raw"), counts) for k in ALL}
    rows = []
    for i, name in enumerate(names):
        ranges = {k: s[i] for k, s in streams.items()}
        lengths = list(map(len, ranges["native"]))
        require(all(list(map(len, v)) == lengths for v in ranges.values()), name + " range lengths")
        data = {k: b"".join(v) for k, v in ranges.items()}
        row = {
            "index": i,
            "case": name,
            "bytes": sum(lengths),
            "lengths": " ".join(map(str, lengths)),
            "native_match": data["native"] == data["pvr"] == data["mtk"],
        }
        for src, dest, key in [("pvr", "mtkplay", "pvr_to_mtk"), ("mtk", "pvrplay", "mtk_to_pvr")]:
            row[key + "_bits"] = sum(
                (x ^ y).bit_count() for x, y in zip(data[src], data[dest], strict=True)
            )
        row["passed"] = len(set(data.values())) == 1
        row.update({k + "_sha256": digest(v) for k, v in data.items()})
        rows.append(row)
    with (out / "deqp-cs.csv").open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    result = {
        "revision": REV,
        "cases": len(names),
        "passed": sum(r["passed"] for r in rows),
        "roster_sha256": digest(cases.read_bytes()),
        "ranges": sum(counts),
        "bytes": sum(r["bytes"] for r in rows),
        "unique_payloads": len({r["native_sha256"] for r in rows}),
        "groups": dict(
            Counter(
                n.split(".")[3]
                if n.startswith("dEQP-VK.compute.pipeline.")
                else n.split(".")[4]
                if n.startswith("dEQP-VK.spirv_assembly.instruction.compute.")
                else n.split(".")[1]
                for n in names
            )
        ),
        "live_match": sum(r["native_match"] for r in rows),
        "traces": {k: digest((out / (k + ".pvrcbn")).read_bytes()) for k in LIVE[1:]},
        "streams": {k: digest((out / (k + ".raw")).read_bytes()) for k in ALL},
        "directions": {
            d: {
                "matches": sum(r[d + "_bits"] == 0 for r in rows),
                "different_bits": sum(r[d + "_bits"] for r in rows),
            }
            for d in ("pvr_to_mtk", "mtk_to_pvr")
        },
    }
    text = json.dumps(result, indent=2) + "\n"
    (out / "deqp-cs.json").write_text(text)
    print(text)
    require(result["passed"] == len(names), "comparison mismatch, see deqp-cs.csv")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("deqp", "pvr", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument(
        "--amber",
        action="store_true",
        help="read coherent Amber buffers on draw or compute fence completion",
    )
    parser.add_argument("--data", type=Path, help="matching CTS vulkan data directory")
    parser.add_argument("--screen-only", action="store_true", help="run only native preflight")
    parser.add_argument(
        "--caselist", type=Path, help="stock CTS test names, one per line, native preflight first"
    )
    args = parser.parse_args()
    if args.screen_only and (not args.caselist or args.report_only):
        parser.error("--screen-only requires --caselist and a new output directory")
    for key in ("deqp", "pvr", "out"):
        setattr(args, key, getattr(args, key).resolve())
    cases = CASES
    if not args.report_only:
        setup(args)
        if args.caselist:
            cases = preflight(args, args.caselist.resolve())
        if args.screen_only:
            return
        run(args, cases, test_names() if cases == CASES else roster(cases))
    elif (args.out / "selected.txt").is_file():
        cases = args.out / "selected.txt"
    report(args.out, cases)


if __name__ == "__main__":
    main()
