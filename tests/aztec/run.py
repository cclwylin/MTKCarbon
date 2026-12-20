#!/usr/bin/env python3
"""Test GFXBench Aztec Ruins Normal at one frame per second of scene time.

Use a fresh directory. --steps can split the workload into separate processes.
A successful report requires every output, including both independent live captures.
"""

import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import re
import resource
import sys
from tempfile import TemporaryDirectory

import config

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bitexact import ROOT, difference, digest, fingerprint, image, run

SIZE = 160 * 90 * 4
RGBA = ROOT / "tests/rgba"
MTK = ROOT / "MTKCarbon"
STEPS = ("native", "pvr_live", "mtk_play", "mtk_live", "pvr_play", "compare")
KEYS = STEPS[:-1]


def stream(folder, key, count):
    path = folder / (key + ".rgba")
    if path.stat().st_size != SIZE * count:
        raise ValueError(f"{path}: expected {count} RGBA8 frames including warmup")
    buf = path.read_bytes()
    return [buf[i : i + SIZE] for i in range(0, len(buf), SIZE)]


def execute(args, phase):
    folder = args.output
    n = args.frames + config.WARMUP
    dest = folder / (phase + ".rgba")
    if dest.exists():
        raise FileExistsError(dest)
    app = (
        config.command(args.package, frames=args.frames)
        if phase in ("native", "pvr_live", "mtk_live")
        else None
    )
    env = dict(LP_NUM_THREADS=1, OMP_NUM_THREADS=1)
    if phase in ("native", "pvr_live"):
        env.update(
            VK_LAYER_PATH=RGBA, VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba", MTK_RGBA=dest, MTK_RGBA_FRAMES=n
        )
        if phase == "pvr_live":
            trace = folder / "pvr.pvrcbn"
            if trace.exists():
                raise FileExistsError(trace)
            env.update(
                VK_LAYER_PATH=f"{args.pvr}/Recorder/Vk/Linux_x86_64:{RGBA}",
                VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon:VK_LAYER_MTK_rgba",
                PVRCARBON_filename=trace,
                PVRCARBON_frame_grab_enable="false",
                PVRCARBON_memory_tracking_mode="compare",
                PVRCARBON_align_recommended="false",
            )
    elif phase == "mtk_live":
        app = [
            MTK,
            "record",
            "--profile",
            "full",
            "--frames",
            str(n),
            "--rgba",
            dest,
            "-o",
            folder / "mtk.pvrcbn",
            "--",
            *app,
        ]
    elif phase == "mtk_play":
        app = [MTK, "play", "--profile", "full", "--frames", str(n), "-o", dest, folder / "pvr.pvrcbn"]
    elif phase == "pvr_play":
        app = [
            args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
            "--offscreen",
            "--preserve-alpha",
            f"--capture-frames=0-{n - 1}",
            f"--capture-frames-path={folder / phase}",
            "--capture-frames-filename-template=pvr_%frame",
            folder / "mtk.pvrcbn",
        ]
    text = run(args, folder, phase, app, **env)
    if phase == "pvr_play":
        if "File loading has finished (0 errors" not in text or "PVRCarbon|Finished" not in text:
            raise ValueError("missing PVR playback completion")
        expected = [folder / phase / f"pvr_{i}.png" for i in range(n)]
        if set((folder / phase).glob("pvr_*.png")) != set(expected):
            raise ValueError("incomplete PVR capture")
        dest.write_bytes(b"".join(image(path) for path in expected))
    elif phase == "mtk_play":
        if not re.search(rf"replayed \d+ records, {n} presents\b", text):
            raise ValueError("incorrect replayed present count")
    else:
        config.verify(folder / (phase + ".log"), args.frames)
    data = stream(folder, phase, n)[config.WARMUP :]
    print(
        phase,
        len(data),
        "frames,",
        len(set(map(digest, data))),
        "distinct",
        digest(b"".join(data)),
        flush=True,
    )


def inspect(args, path):
    """Have the vendor reader independently count draws, dispatches and presents."""
    with TemporaryDirectory() as tmp:
        dest = Path(tmp) / "calls.txt"
        log = run(
            args,
            Path(tmp),
            "inspect",
            [
                args.pvr / "CLI/Linux_x86_64/PVRCarbonToTxt",
                "--single-line",
                "--export-arguments=0",
                f"-o={dest}",
                path,
            ],
        )
        if "File loading has finished (0 errors, 0 warnings)" not in log:
            raise ValueError(f"{path}: vendor reader reported warnings or errors")
        calls = Counter()
        presents = []
        with dest.open() as src:
            for line in src:
                words = line.split()
                if len(words) < 6 or words[1] != "Frame" or words[3] != "Thread":
                    raise ValueError(f"unexpected PVRCarbonToTxt line: {line[:100]}")
                op = words[5]
                if op.startswith(("vkCmdDraw", "vkCmdDispatch")) or op == "vkQueueSubmit":
                    calls[op] += 1
                if op == "vkQueuePresentKHR":
                    if words[-1] != "VK_SUCCESS":
                        raise ValueError(f"failed present in {path}")
                    presents.append(int(words[2]))
        if presents != list(range(args.frames + config.WARMUP)) or not calls["vkCmdDrawIndexed"]:
            raise ValueError(f"{path}: incomplete vendor export")
        return dict(presents=len(presents), calls=dict(calls))


def compare(args):
    folder = args.output
    n = args.frames
    clock = [config.verify(folder / (key + ".log"), n) for key in ("native", "pvr_live", "mtk_live")]
    if not clock[0] == clock[1] == clock[2]:
        raise ValueError("inconsistent scene clocks")
    frames = {key: stream(folder, key, n + config.WARMUP)[config.WARMUP :] for key in KEYS}
    stats = {
        key: {"sha256": digest(b"".join(seq)), "distinct": len(set(map(digest, seq)))}
        for key, seq in frames.items()
    }
    traces = {}
    for rec in ("pvr", "mtk"):
        path = folder / (rec + ".pvrcbn")
        traces[rec] = dict(bytes=path.stat().st_size, sha256=fingerprint(path), **inspect(args, path))
    if traces["pvr"]["calls"] != traces["mtk"]["calls"]:
        raise ValueError("different Vulkan draw, dispatch or submit counts")
    pairs = [("native", k) for k in KEYS[1:]] + [("pvr_live", "mtk_play"), ("mtk_live", "pvr_play")]
    checks = {}
    for a, b in pairs:
        bad = {
            i: difference(x, y)
            for i, (x, y) in enumerate(zip(frames[a], frames[b], strict=True))
            if x != y
        }
        checks[f"{a}_vs_{b}"] = dict(
            exact=n - len(bad), bits=sum(v["bits"] for v in bad.values()), differences=bad
        )
    with (folder / "aztec60.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["scene_frame", "time_ms", "present_index", *(key + "_sha256" for key in KEYS)])
        for i, ms in enumerate(clock[0]):
            writer.writerow([i, ms, i + config.WARMUP, *(digest(frames[k][i]) for k in KEYS)])
    blank = [i for i, data in enumerate(frames["native"]) if len(set(memoryview(data).cast("I"))) < 2]
    ok = not blank and all(v["exact"] == n for v in checks.values()) and stats["native"]["distinct"] == n
    report = dict(
        workload=config.TEST,
        upstream="89aa956f43836798d1eaaab8ec32d3dc8b02eead",
        format="160x90 RGBA8 including alpha",
        time_ms=clock[0],
        step_ms=config.STEP_MS,
        workgroups=config.WORKGROUPS,
        warmup_excluded=config.WARMUP,
        scene_frames=n,
        blank=blank,
        traces=traces,
        streams=stats,
        comparisons=checks,
        passed=ok,
    )
    (folder / "aztec60.json").write_text(json.dumps(report, indent=2) + "\n")
    print("bit-exact" if ok else "FAILED", {k: v["exact"] for k, v in checks.items()}, "blank", blank)
    return ok


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("package", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    p.add_argument("--frames", type=int, choices=range(1, 61), default=60, metavar="N")
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS)
    args = p.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for name in ("package", "output", "pvr"):
        setattr(args, name, getattr(args, name).resolve())
    args.output.mkdir(parents=True, exist_ok=True)
    for phase in args.steps:
        if phase == "compare":
            if not compare(args):
                return 1
        else:
            print("Running", phase, flush=True)
            execute(args, phase)
    return 0


if __name__ == "__main__":
    sys.exit(main())
