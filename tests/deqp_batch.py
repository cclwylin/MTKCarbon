#!/usr/bin/env python3
"""One process and one trace per recorder, one process per playback.

The unmodified dEQP-VK blend tests read back an offscreen image for each
case. They do not call vkQueuePresentKHR. A batch index refers to that
case's completed transfer, in QPA order, not to a vendor presentation ID.
"""

import argparse
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from bitexact import ROOT, digest, fingerprint

VERSION = "c9056165c920332b4a208142a567b50b7fe3ed51"
ROSTER = "41eef51c296c84993c4e110de9aa572ef79334f5fe90f208e5cd68666893ffb9"
N = 1000
FRAME = 32 * 32 * 4
LAYER = ROOT / "tests/aster_readback"
CLI = ROOT / "MTKCarbon"
OPTIONS = ["--buffer-size", str(FRAME), "--frames", str(N)]
FORMATS = ("a2b10g10r10_unorm_pack32", "r16g16_sfloat", "r8g8b8a8_srgb", "r8g8b8a8_unorm")


def select(output):
    count = 0
    names = []
    for line in output.splitlines():
        if not line.startswith("TEST: ") or ".states." not in line:
            continue
        name = line[6:].strip()
        if not any("." + fmt + "." in name for fmt in FORMATS):
            continue
        if ".r16g16_sfloat." in name:
            if ".blend.format." in name or count >= 112:
                continue
            count += 1
        names.append(name)
    data = ("\n".join(names) + "\n").encode()
    if digest(data) != ROSTER:
        raise ValueError("unexpected test list, use the pinned VK-GL-CTS build")
    return data


def qpa(path, names):
    text = path.read_text()
    cases = re.findall(r"^#beginTestCaseResult (\S+)", text, re.M)
    results = re.findall(r'<Result StatusCode="([^"]+)"', text)
    if (
        len(names) != N
        or len(set(names)) != N
        or cases != names
        or results != ["Pass"] * N
        or "#sessionInfo releaseName " + VERSION not in text
        or "#endSession" not in text
    ):
        raise ValueError(f"{path}: expected all 1000 selected cases in order with Pass status")


def execute(args, tag, command, **settings):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("VK_INSTANCE_LAYERS", "VK_LAYER_", "VK_ADD_LAYER_", "MTK_", "PVRCARBON_"))
    }
    env.update(LP_NUM_THREADS="1", OMP_NUM_THREADS="1")
    env.update({k: str(v) for k, v in settings.items()})
    log = args.out / (tag + ".log")
    print(tag, flush=True)
    with log.open("xb") as handle:
        subprocess.run(
            command,
            cwd=args.out,
            env=env,
            check=True,
            timeout=3600,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
    text = log.read_text(errors="replace")
    if "PVRCarbon|ERROR:" in text:
        raise ValueError(f"PVRCarbon errors in {log}")
    return text


def observe(out, tag):
    return dict(
        VK_LAYER_PATH=LAYER,
        VK_INSTANCE_LAYERS="VK_LAYER_MTKCarbon_check",
        MTK_CHECK_SIZE=FRAME,
        MTK_CHECK_FRAMES=N,
        MTK_CHECK_RAW=out / (tag + ".raw"),
    )


def native_screen(log, csv_path):
    """Keep failure reasons. Never use a capability skip to hide a cross-play failure."""
    content = log.read_text()
    names = re.findall(r"^#beginTestCaseResult (\S+)", content, re.M)
    checks = re.findall(r'<Result StatusCode="([^"]+)">([^<]*)</Result>', content)
    if len(names) != len(checks) or not names or "#endSession" not in content:
        raise ValueError("incomplete native capability screen")
    with csv_path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["case", "native_status", "classification", "reason"])
        for name, (status, reason) in zip(names, checks, strict=True):
            state = {"Pass": "ELIGIBLE", "NotSupported": "SKIP"}.get(status, "NATIVE_FAILURE")
            writer.writerow([name, status, state, reason])
    return dict(
        checked=len(names),
        skipped=sum(x == "NotSupported" for x, _ in checks),
        native_failures=sum(x not in ("Pass", "NotSupported") for x, _ in checks),
    )


def record(args):
    out = args.out
    out.mkdir()
    if (args.deqp.parent / "vulkan").is_dir():
        (out / "vulkan").symlink_to(args.deqp.parent / "vulkan", target_is_directory=True)
    listing = execute(
        args,
        "blend",
        [args.deqp, "--deqp-runmode=stdout-caselist", "--deqp-case=dEQP-VK.pipeline.monolithic.blend.*"],
    )
    (out / "batch1000").write_bytes(select(listing))
    # The pinned lavapipe build cannot blend R8G8B8A8_SNORM. Exercise this
    # group only in native CTS to make that exclusion visible.
    snorm = [
        line[6:].strip()
        for line in listing.splitlines()
        if line.startswith("TEST: ") and ".r8g8b8a8_snorm." in line and ".states." in line
    ]
    (out / "snorm").write_text("\n".join(snorm) + "\n")
    execute(args, "snorm", [args.deqp, "--deqp-caselist-file=snorm", "--deqp-log-filename=snorm.qpa"])
    native_screen(out / "snorm.qpa", out / "deqp-native-screen.csv")
    for tag in ("nativebatch", "pvrbatch", "mtkbatch"):
        cmd = [args.deqp, "--deqp-caselist-file=batch1000", "--deqp-log-filename=" + tag + ".qpa"]
        settings = observe(out, tag)
        if tag == "pvrbatch":
            settings.update(
                VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon:" + settings["VK_INSTANCE_LAYERS"],
                VK_LAYER_PATH=f"{args.pvr}/Recorder/Vk/Linux_x86_64:{LAYER}",
                PVRCARBON_filename=out / "pvrbatch.pvrcbn",
                PVRCARBON_frame_grab_enable="false",
                PVRCARBON_memory_tracking_mode="compare",
            )
        if tag == "mtkbatch":
            cmd = [
                CLI,
                "record",
                "--profile",
                "full",
                *OPTIONS,
                "--live-buffer",
                out / "mtkbatch.raw",
                "-o",
                out / "mtkbatch.pvrcbn",
                "--",
                *cmd,
            ]
            settings = {}
        execute(args, tag, cmd, **settings)
        qpa(out / (tag + ".qpa"), (out / "batch1000").read_text().splitlines())


def replay(args):
    out = args.out
    execute(
        args,
        "mtkplay",
        [
            CLI,
            "play",
            out / "pvrbatch.pvrcbn",
            "--profile",
            "offscreen",
            *OPTIONS,
            "-o",
            out / "mtkplay.raw",
        ],
    )
    execute(
        args,
        "pvrplay",
        [args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen", out / "mtkbatch.pvrcbn"],
        **observe(out, "pvrplay"),
    )


def report(out):
    roster = out / "batch1000"
    if fingerprint(roster) != ROSTER:
        raise ValueError("test selection mismatch")
    names = roster.read_text().splitlines()
    if "Successfully created" not in (out / "pvrbatch.log").read_text():
        raise ValueError("PVR capture incomplete")
    vendor = (out / "pvrplay.log").read_text()
    if (
        "PVRCarbon|ERROR:" in vendor
        or "File loading has finished (0 errors" not in vendor
        or "PVRCarbon|Finished" not in vendor
    ):
        raise ValueError("vendor playback failed")
    for tag in ("nativebatch", "pvrbatch", "mtkbatch"):
        qpa(out / (tag + ".qpa"), names)
    streams = {
        tag: (out / (tag + ".raw")).read_bytes()
        for tag in ("nativebatch", "pvrbatch", "mtkplay", "mtkbatch", "pvrplay")
    }
    if any(len(stream) != N * FRAME for stream in streams.values()):
        raise ValueError("missing or extra readback")
    results = []
    for i, name in enumerate(names):
        frames = {k: v[i * FRAME : (i + 1) * FRAME] for k, v in streams.items()}
        hashes = {k + "_sha256": digest(v) for k, v in frames.items()}
        row = dict(
            index=i,
            case=name,
            format=next(fmt for fmt in FORMATS if "." + fmt + "." in name),
            **hashes,
            native_match=frames["nativebatch"] == frames["pvrbatch"] == frames["mtkbatch"],
        )
        for direction, src, dst in [
            ("pvr_to_mtk", "pvrbatch", "mtkplay"),
            ("mtk_to_pvr", "mtkbatch", "pvrplay"),
        ]:
            row[direction + "_bits"] = sum(
                (x ^ y).bit_count() for x, y in zip(frames[src], frames[dst], strict=True)
            )
        row["passed"] = len(set(hashes.values())) == 1 and len(set(frames.values())) == 1
        results.append(row)
    with (out / "deqp-batch1000.csv").open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=results[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    screen = native_screen(out / "snorm.qpa", out / "deqp-native-screen.csv")
    result = dict(
        revision=VERSION,
        stock_cts=True,
        batch_sha256=ROSTER,
        frames=N,
        native_screen=screen,
        definition="one 32x32 raw VkImage transfer per CTS result, QPA order, no presentation",
        formats={fmt: sum(row["format"] == fmt for row in results) for fmt in FORMATS},
        width=32,
        height=32,
        frame_bytes=FRAME,
        qpa_passes_per_run=N,
        passed=sum(r["passed"] for r in results),
        independent_images=len(set(r["nativebatch_sha256"] for r in results)),
        native_matches=sum(r["native_match"] for r in results),
        traces={tag: fingerprint(out / (tag + ".pvrcbn")) for tag in ("pvrbatch", "mtkbatch")},
        stream_sha256={k: sha256(v).hexdigest() for k, v in streams.items()},
        directions={
            d: dict(
                matches=sum(r[d + "_bits"] == 0 for r in results),
                different_bits=sum(r[d + "_bits"] for r in results),
            )
            for d in ["pvr_to_mtk", "mtk_to_pvr"]
        },
    )
    text = json.dumps(result, indent=2) + "\n"
    print(text)
    (out / "deqp-batch1000.json").write_text(text)
    return int(result["passed"] != N)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deqp", type=Path)
    parser.add_argument("pvr", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--stage", choices=["all", "record", "replay", "report"], default="all")
    args = parser.parse_args()
    for key in ("deqp", "pvr", "out"):
        setattr(args, key, getattr(args, key).resolve())
    if args.stage in ("all", "record"):
        record(args)
    if args.stage in ("all", "replay"):
        replay(args)
    if args.stage in ("all", "report"):
        sys.exit(report(args.out))
