#!/usr/bin/env python3
"""Check the first presented RGBA8 image of each successful Sascha graphics control.

Run reference first, then play and record independently, then summary. Each
subprocess receives a fresh empty working directory. Use a new output root
for a different reference set or runtime. --retry keeps earlier artifacts.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
NAMES = (ROOT / "tests/sascha.txt").read_text().split()
SIZE = (160, 90)
FLAGS = "-b -bw 0 -bfs 1 -w 160 -h 90".split()
STAGES = ("reference", "play", "record")


def run(args, work, label, command, **settings):
    cwd = work / label
    cwd.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            (
                "PVRCARBON_",
                "SASCHA_",
                "MTK_",
                "VK_SCREENSHOT_",
                "VK_INSTANCE_LAYERS",
                "VK_LAYER_",
                "VK_ADD_LAYER_",
                "VK_IMPLICIT_LAYER_PATH",
                "LD_PRELOAD",
            )
        )
    }
    env.update(LP_NUM_THREADS="2", OMP_NUM_THREADS="2")
    env.update({k: str(v) for k, v in settings.items()})
    log = work / (label + ".log")
    with log.open("wb") as f:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=f,
            stderr=subprocess.STDOUT,
            timeout=args.timeout,
        )
    text = log.read_text(errors="replace")
    errors = [line for line in text.splitlines() if "PVRCarbon|ERROR:" in line]
    if result.returncode or errors:
        diagnostic = errors[0] if errors else " ".join(text.splitlines()[-3:])
        raise ValueError(f"{label} exit {result.returncode}: {diagnostic[:400]}")
    return text


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        while chunk := src.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def image(path):
    if path.suffix == ".png":
        with Image.open(path) as im:
            if im.size != SIZE or im.mode != "RGBA":
                raise ValueError(f"{path.name}: expected RGBA8 160x90, got {im.mode} {im.size}")
            return im.tobytes()
    if path.stat().st_size != SIZE[0] * SIZE[1] * 4:
        raise ValueError(f"{path.name}: wrong raw RGBA8 byte length")
    return path.read_bytes()


def difference(a, b):
    xor = bytes(x ^ y for x, y in zip(a, b, strict=True))
    return dict(
        bits=sum(v.bit_count() for v in xor),
        bytes=len(xor) - xor.count(0),
        pixels=sum(bool(v) for v in memoryview(xor).cast("I")),
        alpha_bytes=sum(bool(v) for v in xor[3::4]),
    )


def oracle(args, work, trace):
    text = run(
        args,
        work,
        "pvr",
        [
            args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
            "--offscreen",
            "--preserve-alpha",
            "--capture-frames=0",
            f"--capture-frames-path={work}",
            "--capture-frames-filename-template=pvr_%frame",
            trace,
        ],
    )
    if "File loading has finished (0 errors" not in text or "PVRCarbon|Finished" not in text:
        raise ValueError("PVRCarbonPlayer did not confirm loading")
    return image(work / "pvr_0.png")


def reference(args, name, work, row):
    native = work / "native.rgba"
    text = run(
        args,
        work,
        "sample",
        [args.bin / name, *FLAGS],
        VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba",
        VK_LAYER_PATH=ROOT / "tests/rgba",
        MTK_RGBA=native,
    )
    if not re.search(r"frames\s*:\s*1\b", text):
        raise ValueError("sample did not render one benchmark frame")
    direct = image(native)
    row["native_sha256"] = digest(direct)
    trace = args.baseline / name / "reference.pvrcbn"
    row["trace_sha256"] = fingerprint(trace)
    vendor = oracle(args, work, trace)
    row["pvr_sha256"] = digest(vendor)
    row["difference"] = difference(direct, vendor)


def eligible(args):
    for name in args.only or NAMES:
        if name in ("renderheadless", "computeheadless"):
            continue
        result = args.baseline / name / "reference.json"
        if json.loads(result.read_text())["status"] == "control":
            yield name


def process(args, name):
    folder = args.output / name
    folder.mkdir(exist_ok=True)
    cache = folder / (args.stage + ".json")
    if cache.exists() and not args.retry:
        saved = json.loads(cache.read_text())
        if args.stage == "record" and saved.get("align_buffers", False) != args.align_buffers:
            raise ValueError("different buffer alignment policy, use --retry or a fresh output directory")
        return saved
    work = folder / args.stage
    i = 1
    while work.exists():
        i += 1
        work = folder / f"{args.stage}.{i}"
    work.mkdir()
    row = {"directory": work.name}
    if args.stage == "record":
        row["align_buffers"] = args.align_buffers
    try:
        if args.stage == "reference":
            reference(args, name, work, row)
        else:
            cross(args, name, work, row)
        checks = [
            row[key]["bits"]
            for key in ("difference", "live_vs_native", "vs_native", "vs_recorder")
            if key in row
        ]
        row["status"] = "mismatch" if any(checks) else "match"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        row.update(status="error", error=str(exc))
    # Keep complete history inside each attempt, publish cache only when complete.
    payload = json.dumps(row, indent=2) + "\n"
    (work / "result.json").write_text(payload)
    pending = work / "pending.json"
    pending.write_text(payload)
    pending.replace(cache)
    print(name, args.stage, row["status"], row.get("error", row.get("difference")), flush=True)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=(*STAGES, "summary"))
    p.add_argument("bin", type=Path)
    p.add_argument("baseline", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--pvr", type=Path, default=os.getenv("PVR"))
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument("--align-buffers", action="store_true",
                   help="record with MTKCarbon's optional 256-byte buffer alignment")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--only", nargs="+", choices=NAMES)
    p.add_argument(
        "--retry", action="store_true", help="rerun selected cases, preserving prior attempts"
    )
    args = p.parse_args()
    if args.align_buffers and args.stage != "record":
        p.error("--align-buffers only applies to record")
    if args.stage in ("reference", "record") and not args.pvr:
        p.error("set PVR or specify --pvr")
    if args.pvr:
        args.pvr = args.pvr.resolve()
    for attr in ("bin", "baseline", "output"):
        setattr(args, attr, getattr(args, attr).resolve())
    args.output.mkdir(parents=True, exist_ok=True)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    names = list(dict.fromkeys(eligible(args)))
    if not names:
        p.error("no eligible presented controls")
    if args.stage == "summary":
        return summary(args, names)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(lambda name: process(args, name), names))
    print(args.stage, Counter(r["status"] for r in rows))
    return int(any(r["status"] != "match" for r in rows))


def cross(args, name, work, row):
    folder = work.parent
    reference_row = json.loads((folder / "reference.json").read_text())
    if reference_row["status"] not in ("match", "mismatch"):
        raise ValueError("no complete reference run")
    saved = folder / reference_row["directory"]
    direct = image(saved / "native.rgba")
    oracle_frame = image(saved / "pvr_0.png")
    if (
        digest(direct) != reference_row["native_sha256"]
        or digest(oracle_frame) != reference_row["pvr_sha256"]
    ):
        raise ValueError("reference images have changed, rerun reference with --retry")
    row["reference_directory"] = saved.name
    tool = ROOT / "MTKCarbon"
    if args.stage == "play":
        # Pass only the original trace as input. No application replay or template.
        output = work / "out.rgba"
        baseline = args.baseline / name
        trace = baseline / "reference.pvrcbn"
        control = json.loads((baseline / "reference.json").read_text())
        row["trace_sha256"] = fingerprint(trace)
        # record_rgba.py supplies a live observer capture from the very same
        # execution that produced the official input file.
        observed = None
        if "live_sha256" in control:
            if row["trace_sha256"] != control["trace_sha256"]:
                raise ValueError("reference trace changed after recording")
            observed = image(baseline / "live.rgba")
            row["recorder_sha256"] = digest(observed)
            if row["recorder_sha256"] != control["live_sha256"] or observed != direct:
                raise ValueError("PVR recorder image changed or differs from native")
        run(args, work, "mtk", [tool, "play", trace, "--profile", "full", "-o", output])
        replay = image(output)
        row["mtk_sha256"] = digest(replay)
        row["vs_native"] = difference(replay, direct)
        if observed is not None:
            row["vs_recorder"] = difference(replay, observed)
        row["difference"] = difference(replay, oracle_frame)
    else:
        # Compare the actual image at the writer's present to the independent
        # playback of that capture. Measure both against the direct run too.
        live_path = work / "live.rgba"
        trace = work / "mtk.pvrcbn"
        try:
            run(
                args,
                work,
                "mtk",
                [
                    tool,
                    "record",
                    "--profile",
                    "full",
                    *(["--align-buffers"] if args.align_buffers else []),
                    "--rgba",
                    live_path,
                    "-o",
                    trace,
                    "--",
                    args.bin / name,
                    *FLAGS,
                ],
            )
        finally:
            if live_path.is_file():
                live = image(live_path)
                row["live_sha256"] = digest(live)
                row["live_vs_native"] = difference(live, direct)
            if trace.is_file():
                row["trace_bytes"] = trace.stat().st_size
                row["trace_sha256"] = fingerprint(trace)
        if "live_sha256" not in row:
            raise ValueError("no live RGBA readback")
        if not row.get("trace_bytes"):
            raise ValueError("no MTKCarbon capture")
        replay = oracle(args, work, trace)
        row["pvr_sha256"] = digest(replay)
        row["vs_native"] = difference(replay, direct)
        row["difference"] = difference(replay, live)


def summary(args, names):
    samples = []
    for name in names:
        row = {"name": name}
        control = json.loads((args.baseline / name / "reference.json").read_text())
        for stage in STAGES:
            cache = args.output / name / (stage + ".json")
            data = json.loads(cache.read_text()) if cache.is_file() else {"status": "missing"}
            if "reference_directory" in data and data["reference_directory"] != row["reference"].get(
                "directory"
            ):
                data.update(status="stale", error="reference changed, rerun this direction with --retry")
            if (
                stage == "play"
                and data["status"] in ("match", "mismatch")
                and "live_sha256" in control
                and (
                    control["trace_sha256"] != data.get("trace_sha256")
                    or control["live_sha256"] != data.get("recorder_sha256")
                )
            ):
                data.update(status="stale", error="official recording changed, rerun play with --retry")
            row[stage] = data
        samples.append(row)
    totals = {stage: Counter(r[stage]["status"] for r in samples) for stage in STAGES}
    both = sum(r["play"]["status"] == r["record"]["status"] == "match" for r in samples)
    all_equal = sum(
        all(r[stage]["status"] == "match" for stage in STAGES)
        and r["record"]["live_sha256"] == r["reference"]["native_sha256"]
        for r in samples
    )
    report = {
        "frame": "160x90 RGBA8, first present, raw row order and straight alpha bytes",
        "comparisons": {
            "reference": "native vs original PVRCarbonPlayer playback",
            "play": "MTKCarbon playback vs original PVRCarbonPlayer playback",
            "record": "PVRCarbonPlayer playback of new MTKCarbon file vs writer live image",
            "vs_native": "playback vs native",
            "vs_recorder": "MTKCarbon playback vs PVR recorder live image (if observed)",
            "live_vs_native": "writer live image vs native",
        },
        "count": len(samples),
        "status": totals,
        "both_directions_match": both,
        "both_directions_and_native_match": all_equal,
        "samples": samples,
    }
    (args.output / "bitexact.json").write_text(json.dumps(report, indent=2) + "\n")
    with (args.output / "bitexact.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        metrics = ["bits", "bytes", "pixels", "alpha_bytes"]
        writer.writerow(
            [
                "name",
                "stage",
                "status",
                *metrics,
                *["vs_native_" + k for k in metrics],
                *["live_vs_native_" + k for k in metrics],
                "native_sha256",
                "pvr_sha256",
                "mtk_sha256",
                "live_sha256",
                "trace_bytes",
                "error",
                "trace_sha256",
                "recorder_sha256",
                *["vs_recorder_" + k for k in metrics],
            ]
        )
        for row in samples:
            for stage in STAGES:
                result = row[stage]
                diffs = [
                    result.get(key, {}).get(m)
                    for key in ("difference", "vs_native", "live_vs_native")
                    for m in metrics
                ]
                writer.writerow(
                    [
                        row["name"],
                        stage,
                        result["status"],
                        *diffs,
                        row["reference"].get("native_sha256"),
                        (result if stage == "record" else row["reference"]).get("pvr_sha256"),
                        result.get("mtk_sha256"),
                        result.get("live_sha256"),
                        result.get("trace_bytes"),
                        result.get("error"),
                        result.get("trace_sha256"),
                        result.get("recorder_sha256"),
                        *[result.get("vs_recorder", {}).get(m) for m in metrics],
                    ]
                )
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, indent=2))
    return int(all_equal != len(samples))


if __name__ == "__main__":
    sys.exit(main())
