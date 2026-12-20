#!/usr/bin/env python3
"""One-frame, source-assisted command regression for a pinned Sascha checkout.
Run reference, then cross, then summary. Use a new workspace for a new baseline.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
NAMES = (ROOT / "tests/sascha.txt").read_text().split()
SUBSET = set((ROOT / "tests/sascha_subset73.txt").read_text().split())
STANDALONE = {"renderheadless", "computeheadless"}


def invoke(work, stage, command, **settings):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("PVRCARBON_", "SASCHA_", "VK_SCREENSHOT_", "VK_INSTANCE_LAYERS", "VK_LAYER_")
        )
    }
    env.update(LP_NUM_THREADS="2", OMP_NUM_THREADS="2")
    env.update({k: str(v) for k, v in settings.items()})
    # In particular, imgui persists layout to imgui.ini. Each execution
    # must start from a clean working directory to get the same geometry.
    with tempfile.TemporaryDirectory(dir=work) as cwd, (work / f"{stage}.log").open("wb") as log:
        result = subprocess.run(
            command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=120
        )
    text = (work / f"{stage}.log").read_text(errors="replace")
    if result.returncode:
        lines = [s for s in text.splitlines() if "ERROR:" in s]
        if not lines:
            lines = [
                s for s in text.splitlines() if s and "Using" not in s and not s.startswith("PVRCarbon|")
            ]
        raise ValueError(f"{stage} exit {result.returncode} " + (" ".join(lines[-3:])[:220]))
    return text


def original_player(args, work, trace, stage, capture=True):
    cmd = [args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen"]
    if capture:
        cmd += [
            "--capture-frames=0",
            f"--capture-frames-path={work}",
            f"--capture-frames-filename-template={stage}_%frame",
        ]
    text = invoke(work, stage, [*cmd, trace])
    if "File loading has finished (0 errors" not in text:
        raise ValueError(f"{stage} did not confirm successful loading")


def app(args, name):
    cmd = [args.bin / name]
    if name not in STANDALONE:
        cmd += "-b -bw 0 -bfs 1 -w 160 -h 90".split()
    return cmd


def reference(args, name, work):
    trace = work / "reference.pvrcbn"
    text = invoke(
        work,
        "ref",
        app(args, name),
        VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon",
        VK_LAYER_PATH=args.pvr / "Recorder/Vk/Linux_x86_64",
        PVRCARBON_filename=trace,
        PVRCARBON_frame_grab_enable="false",
        PVRCARBON_memory_tracking_mode="compare",
    )
    if name not in STANDALONE and not re.search(r"frames\s*:\s*1\b", text):
        raise ValueError(
            "no benchmark frame: "
            + " ".join(s for s in text.splitlines() if not s.startswith("PVRCarbon|"))[:240]
        )
    if not trace.is_file():
        raise ValueError("missing reference trace")
    original_player(args, work, trace, "oracle", name not in STANDALONE)
    if name not in STANDALONE and not (work / "oracle_0.png").exists():
        raise ValueError("missing oracle frame")
    return dict(status="control", bytes=trace.stat().st_size)


def picture(path):
    with Image.open(path) as im:
        if im.size != (160, 90):
            raise ValueError(f"wrong image dimensions {im.size}")
        return im.convert("RGB").tobytes()


def cross(args, name, work):
    trace = work / "reference.pvrcbn"
    app_cmd = app(args, name)
    result = {"status": "checked"}
    for direction in ("play", "record"):
        target = work / ("play.json" if direction == "play" else "mtk.pvrcbn")
        cmd = [ROOT / "MTKCarbon", "sascha", direction, trace, "-o", target]
        if name not in STANDALONE:
            cmd += ["--shot", os.environ["SHOT"]]
        try:
            text = invoke(work, "mtk-" + direction, [*cmd, "--", *app_cmd])
            run_data = json.loads(text.strip().splitlines()[-1])
            row = {"commands": run_data["commands"], "presents": run_data["presents"]}
            if direction == "record":
                row["changed_commands"] = run_data["changed_commands"]
                original_player(args, work, target, "vendor", name not in STANDALONE)
            if name in STANDALONE:
                row["status"] = "commands_only"
            else:
                live = picture(Path(str(target) + ".ppm"))
                vendor = picture(work / ("oracle_0.png" if direction == "play" else "vendor_0.png"))
                row.update(
                    live=hashlib.sha256(live).hexdigest(),
                    vendor=hashlib.sha256(vendor).hexdigest(),
                    different_rgb_bytes=sum(a != b for a, b in zip(live, vendor)),
                    status="match" if live == vendor else "mismatch",
                )
            result[direction] = row
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, IndexError) as e:
            result[direction] = {"status": "blocked", "error": str(e)}
    result["status"] = "/".join(result[d]["status"] for d in ("play", "record"))
    return result


def summary(args):
    import collections
    import csv

    report = []
    for name in NAMES:
        work = args.output / name
        row = dict(name=name, subset73=name in SUBSET)
        for stage in ("reference", "cross"):
            path = work / (stage + ".json")
            if path.exists():
                row[stage] = json.loads(path.read_text())
        if row.get("reference", {}).get("status") == "blocked" and (work / "oracle.log").is_file():
            error = next(
                (
                    x
                    for x in (work / "oracle.log").read_text(errors="replace").splitlines()
                    if "PVRCarbon|ERROR:" in x
                ),
                None,
            )
            if error:
                row["reference"]["player_diagnostic"] = error
        report.append(row)

    def status(row):
        return row.get("cross", row.get("reference", {"status": "missing"}))["status"]

    totals = collections.Counter(map(status, report))
    subset = collections.Counter(status(r) for r in report if r["subset73"])
    changed = sum(r.get("cross", {}).get("record", {}).get("changed_commands", 0) for r in report)
    data = {
        "mode": "source-assisted commands, first frame RGB",
        "total": len(report),
        "status": totals,
        "subset73_status": subset,
        "changed_commands": changed,
        "samples": report,
    }
    (args.output / "sascha.json").write_text(json.dumps(data, indent=2) + "\n")
    with (args.output / "sascha.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(
            [
                "name",
                "subset73",
                "reference",
                "PVR_to_MTK",
                "MTK_to_PVR",
                "commands",
                "changed_commands",
                "play_rgb_diff",
                "record_rgb_diff",
                "diagnostic",
            ]
        )
        for row in report:
            ref = row.get("reference", {})
            cross = row.get("cross", {})
            play, record = cross.get("play", {}), cross.get("record", {})
            diagnostic = " ".join(x.get("error", "") for x in (ref, play, record)).strip()
            if ref.get("player_diagnostic"):
                diagnostic = diagnostic + " " + ref["player_diagnostic"]
            writer.writerow(
                [
                    row["name"],
                    row["subset73"],
                    ref.get("status"),
                    play.get("status"),
                    record.get("status"),
                    play.get("commands"),
                    record.get("changed_commands"),
                    play.get("different_rgb_bytes"),
                    record.get("different_rgb_bytes"),
                    diagnostic,
                ]
            )
    print(totals, "Sascha subset", subset, "changed commands", changed)
    return int(any(key not in {"match/match", "commands_only/commands_only", "blocked"}
                   for key in totals))


def process(args, name):
    work = args.output / name
    work.mkdir(parents=True, exist_ok=True)
    result = work / (args.stage + ".json")
    if result.exists():
        return
    if args.stage == "cross":
        baseline = work / "reference.json"
        if not baseline.exists() or json.loads(baseline.read_text())["status"] != "control":
            return
    try:
        row = (reference if args.stage == "reference" else cross)(args, name, work)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as e:
        row = dict(status="blocked", error=str(e))
    result.write_text(json.dumps(row, indent=2) + "\n")
    print(name, row["status"], row.get("error", ""), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["reference", "cross", "summary"])
    parser.add_argument("bin", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--pvr", default=os.environ.get("PVR"), type=Path, required="PVR" not in os.environ
    )
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--only", nargs="+", choices=NAMES)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.bin = args.bin.resolve()
    args.pvr = args.pvr.resolve()
    args.output.mkdir(exist_ok=True, parents=True)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if args.stage == "summary":
        return summary(args)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(lambda name: process(args, name), args.only or NAMES))


if __name__ == "__main__":
    sys.exit(main())
