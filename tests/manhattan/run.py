#!/usr/bin/env python3
"""Run one Manhattan variant with independent live and cross-player readbacks.

Use the patched testfw_app package and a fresh output directory. Native frames
are read from the EGL pbuffer, bottom row first, including the alpha channel.
The --steps option allows capture, playback and comparison in separate jobs.
"""

import argparse
import csv
import ctypes as C
import json
import os
import resource
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import config

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bitexact import ROOT, difference, digest, fingerprint, image, run

sys.path.insert(0, str(ROOT))
import gles_record

LIVE = ("native", "pvr_live", "mtk_live")
KEYS = (*LIVE, "mtk_play", "pvr_play")
STEPS = (*KEYS, "compare")
MTK = ROOT / "MTKCarbon"
SIZE = 160 * 90 * 4


def library(soname, symbol):
    """Locate the system implementation before installing either recorder."""
    module = C.CDLL(soname)
    info = (C.c_void_p * 4)()
    if not C.CDLL(None).dladdr(getattr(module, symbol), C.byref(info)):
        raise ValueError(f"cannot locate {soname}")
    return Path(os.fsdecode(C.string_at(info[0]))).resolve(strict=True)


def stream(args, phase):
    path = args.output / f"{phase}.rgba"
    if path.stat().st_size != args.frames * SIZE:
        raise ValueError(f"{path}: expected {args.frames} 160×90 RGBA8 frames")
    data = path.read_bytes()
    return [data[i : i + SIZE] for i in range(0, len(data), SIZE)]


def png_frames(args):
    """Official PNG screenshots are top-down. Convert to GL row order."""
    path = args.output / "pvr_play"
    expected = [path / f"pvr_{i}.png" for i in range(args.frames)]
    if set(path.glob("pvr_*.png")) != set(expected):
        raise ValueError("missing or extra PowerVR screenshot")
    for file in expected:
        raw = image(file)
        yield b"".join(raw[i : i + 640] for i in range(SIZE - 640, -1, -640))


def verify_log(args, phase):
    path = args.output / (phase + ".log")
    text = path.read_text(errors="replace")
    if "PVRCarbon|ERROR:" in text:
        raise ValueError(f"PowerVR errors in {path}")
    if phase == "pvr_play" and (
        "File loading has finished (0 errors, 0 warnings)" not in text
        or "PVRCarbon|Finished" not in text
    ):
        raise ValueError(f"PowerVR playback incomplete: {path}")
    if phase == "pvr_live" and "PVRCarbon|Successfully created" not in text:
        raise ValueError(f"PowerVR recording incomplete: {path}")
    if phase == "mtk_live" and "MTKCarbon recorded gles ->" not in text:
        raise ValueError(f"MTK recording incomplete: {path}")
    if phase == "mtk_play":
        result = json.loads(text)
        expected = {
            "profile": "gles",
            "frames": args.frames,
            "format": "RGBA8",
            "row_order": "bottom-up",
        }
        if any(result.get(k) != v for k, v in expected.items()):
            raise ValueError(f"unexpected MTK playback format: {path}")
        data = result.get("readback", [])
        if (
            len(data) != 1
            or data[0].get("bytes") != args.frames * SIZE
            or data[0].get("sha256") != fingerprint(path.with_suffix(".rgba"))
        ):
            raise ValueError(f"MTK playback readback differs from log: {path}")
    if phase in LIVE:
        return config.verify(path, args.version, args.frames)
    return None


def execute(args, phase):
    folder = args.output
    dest = folder / (phase + ".rgba")
    if dest.exists():
        raise FileExistsError(dest)
    env = {
        "EGL_PLATFORM": "surfaceless",
        "LIBGL_ALWAYS_SOFTWARE": 1,
        "LP_NUM_THREADS": 1,
        "OMP_NUM_THREADS": 1,
        "MANHATTAN_RGBA": "",
    }
    opts = ["--profile", "gles", "--frames", str(args.frames)]
    if phase in LIVE:
        app = config.command(args.package, args.version, frames=args.frames)
        env.update(MANHATTAN_GLES=args.gles, MANHATTAN_RGBA=dest)
        if phase == "pvr_live":
            trace = folder / "pvr.pvrcbn"
            if trace.exists():
                raise FileExistsError(trace)
            env.update(
                PVRCARBON_filename=trace,
                PVRCARBON_frame_grab_enable="false",
                PVRCARBON_compress_bundle="none",
                PVRCARBON_host_library_egl=args.egl,
                PVRCARBON_host_library_glesv2=args.gles,
                LD_LIBRARY_PATH=f"{args.pvr}/Recorder/GLES/Linux_x86_64:{os.getenv('LD_LIBRARY_PATH', '')}",
            )
        if phase == "mtk_live":
            app = [MTK, "record", *opts, "-o", folder / "mtk.pvrcbn", "--", *app]
    elif phase == "mtk_play":
        app = [MTK, "play", *opts, "-o", dest, folder / "pvr.pvrcbn"]
    else:
        observer = gles_record.environment(folder / "player-egl", dest)
        for key in ("MTK_GLES_EGL", "MTK_GLES_RGBA", "LD_PRELOAD", "LD_LIBRARY_PATH"):
            env[key] = observer[key]
        env.update(MTK_GLES_RGBA8=1, MTK_GLES_D24S8=1)
        app = [
            args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
            "--offscreen",
            "--preserve-alpha",
            f"--capture-frames=0-{args.frames - 1}",
            f"--capture-frames-path={folder / phase}",
            "--capture-frames-filename-template=pvr_%frame",
            folder / "mtk.pvrcbn",
        ]
    run(args, folder, phase, app, **env)
    verify_log(args, phase)
    data = stream(args, phase)
    if phase == "pvr_play" and data != list(png_frames(args)):
        raise ValueError("PowerVR screenshots and direct bottom-up readbacks differ")
    if phase in ("pvr_live", "mtk_live") and not (folder / (phase[:3] + ".pvrcbn")).stat().st_size:
        raise ValueError("empty recording")
    print(
        phase, len(data), "frames", len(set(data)), "distinct", digest(b"".join(data)), flush=True
    )


def inspect(args, path):
    """Validate both binary streams with the independent vendor decoder."""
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
        frames = []
        order = []
        with dest.open(errors="replace") as src:
            for line in src:
                words = line.split()
                if len(words) < 6 or words[1] != "Frame" or words[3] != "Thread":
                    raise ValueError(f"bad PVRCarbonToTxt output: {line[:120]}")
                op = words[5]
                if (op.startswith("glDraw") and op != "glDrawBuffers") or op.startswith(
                    "glDispatch"
                ):
                    if int(words[2]) != len(frames):
                        raise ValueError(f"unexpected draw frame: {line[:120]}")
                    calls[op] += 1
                    order.append((len(frames), op))
                if op == "eglSwapBuffers":
                    if words[-1] != "EGL_TRUE":
                        raise ValueError("failed pbuffer swap")
                    frames.append(int(words[2]))
        if frames != list(range(args.frames)) or {n for n, _ in order} != set(frames):
            raise ValueError(f"{path}: missing scene draws or swaps")
        return {"presents": len(frames), "calls": dict(calls)}, order


def compare(args):
    folder = args.output
    times = {phase: verify_log(args, phase) for phase in KEYS}
    if not times["native"] == times["mtk_live"] == times["pvr_live"]:
        raise ValueError("different scene clocks")
    frames = {phase: stream(args, phase) for phase in KEYS}
    if frames["pvr_play"] != list(png_frames(args)):
        raise ValueError("PowerVR screenshot sequence differs from raw readbacks")
    streams = {
        k: {"sha256": digest(b"".join(seq)), "distinct": len(set(seq))} for k, seq in frames.items()
    }
    traces = {}
    sequences = {}
    for rec in ("pvr", "mtk"):
        path = folder / (rec + ".pvrcbn")
        details, sequences[rec] = inspect(args, path)
        lines = "".join(f"{frame} {op}\n" for frame, op in sequences[rec])
        traces[rec] = {
            "bytes": path.stat().st_size,
            "sha256": fingerprint(path),
            "draw_dispatch_order_sha256": digest(lines.encode("ascii")),
            **details,
        }
    pairs = [("native", k) for k in KEYS[1:]] + [("pvr_live", "mtk_play"), ("mtk_live", "pvr_play")]
    checks = {}
    for a, b in pairs:
        bad = {
            i: difference(x, y)
            for i, (x, y) in enumerate(zip(frames[a], frames[b], strict=True))
            if x != y
        }
        checks[f"{a}_vs_{b}"] = {
            "exact": args.frames - len(bad),
            "bits": sum(x["bits"] for x in bad.values()),
            "differences": bad,
        }
    stem = f"manhattan{args.version}_{args.frames}"
    with (folder / (stem + ".csv")).open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(
            ["scene_frame", "time_ms", "present_index", *(name + "_sha256" for name in KEYS)]
        )
        for i, ms in enumerate(times["native"]):
            writer.writerow([i, ms, i, *(digest(frames[name][i]) for name in KEYS)])
    blank = [
        i for i, data in enumerate(frames["native"]) if len(set(memoryview(data).cast("I"))) < 2
    ]
    same_calls = traces["pvr"]["calls"] == traces["mtk"]["calls"]
    same_order = sequences["pvr"] == sequences["mtk"]
    passed = (
        not blank
        and same_calls
        and same_order
        and all(x["exact"] == args.frames for x in checks.values())
        and streams["native"]["distinct"] == args.frames
    )
    report = {
        "workload": config.TESTS[args.version],
        "upstream": "89aa956f43836798d1eaaab8ec32d3dc8b02eead",
        "format": "160x90 RGBA8, bottom row first, alpha preserved",
        "time_ms": times["native"],
        "step_ms": config.STEP_MS,
        "scene_frames": args.frames,
        "blank": blank,
        "streams": streams,
        "traces": traces,
        "comparisons": checks,
        "png_matches_raw": True,
        "same_draw_dispatch_counts": same_calls,
        "same_draw_dispatch_order": same_order,
        "passed": passed,
    }
    (folder / (stem + ".json")).write_text(json.dumps(report, indent=2) + "\n")
    print(
        "bit-exact" if passed else "FAILED",
        {k: v["exact"] for k, v in checks.items()},
        "blank",
        blank,
        "equal draw and dispatch order",
        same_order,
    )
    return passed


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("package", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--version", choices=("30", "31"), required=True)
    p.add_argument("--frames", type=int, choices=range(1, 61), default=60, metavar="N")
    p.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS)
    p.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    p.add_argument("--gles", type=Path, default=os.getenv("MANHATTAN_GLES"))
    p.add_argument("--egl", type=Path)
    p.add_argument("--timeout", type=int, default=1800)
    args = p.parse_args()
    args.egl = args.egl or library("libEGL.so.1", "eglGetDisplay")
    args.gles = args.gles or library("libGLESv2.so.2", "glReadPixels")
    for name in ("package", "output", "pvr", "egl", "gles"):
        setattr(args, name, getattr(args, name).resolve())
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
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
