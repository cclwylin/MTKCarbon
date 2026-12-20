#!/usr/bin/env python3
"""Record the eligible Sascha controls under PVRCarbon, observing live RGBA8.

Default to a fresh capture of every presented case in tests/sascha90.txt. Use a fresh output directory to produce
reference.pvrcbn and reference.json per control, suitable for bitexact.py play.
The observer is below the recorder, so its own copy is not recorded.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys

from bitexact import FLAGS, NAMES, ROOT, difference, digest, eligible, fingerprint, image, run


def capture(args, name):
    work = args.output / name
    cache = work / "reference.json"
    if cache.exists():
        return json.loads(cache.read_text())
    work.mkdir()
    trace = work / "reference.pvrcbn"
    live_file = work / "live.rgba"
    result = {"status": "blocked"}
    try:
        if args.fresh:
            native = work / "native.rgba"
            run(
                args,
                work,
                "native",
                [args.bin / name, *FLAGS],
                VK_LAYER_PATH=ROOT / "tests/rgba",
                VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba",
                MTK_RGBA=native,
            )
            direct = image(native)
        else:
            source = args.exact / name
            saved = json.loads((source / "reference.json").read_text())
            direct = image(source / saved["directory"] / "native.rgba")
            if digest(direct) != saved["native_sha256"]:
                raise ValueError("direct reference changed")
        result["native_sha256"] = digest(direct)
        text = run(
            args,
            work,
            "sample",
            [args.bin / name, *FLAGS],
            VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon:VK_LAYER_MTK_rgba",
            VK_LAYER_PATH=os.pathsep.join(
                [str(args.pvr / "Recorder/Vk/Linux_x86_64"), str(ROOT / "tests/rgba")]
            ),
            MTK_RGBA=live_file,
            PVRCARBON_filename=trace,
            PVRCARBON_frame_grab_enable="false",
            PVRCARBON_memory_tracking_mode="compare",
        )
        if not re.search(r"frames\s*:\s*1\b", text):
            raise ValueError("sample did not render one benchmark frame")
        live = image(live_file)
        result["live_sha256"] = digest(live)
        result["difference"] = difference(live, direct)
        if not trace.is_file() or not trace.stat().st_size or "Successfully created" not in text:
            raise ValueError("PVRCarbon did not confirm a completed recording")
        result["bytes"] = trace.stat().st_size
        result["trace_sha256"] = fingerprint(trace)
        result["status"] = "mismatch" if result["difference"]["bits"] else "control"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)
    temp = work / "pending.json"
    temp.write_text(json.dumps(result, indent=2) + "\n")
    temp.replace(cache)
    print(name, result["status"], result.get("error", result.get("difference")), flush=True)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bin", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--exact", type=Path)
    p.add_argument("--only", nargs="+", choices=NAMES)
    p.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    p.add_argument("--jobs", type=int, choices=(1, 2), default=2)
    p.add_argument("--timeout", type=int, default=240)
    args = p.parse_args()
    args.fresh = args.baseline is None and args.exact is None
    if (args.baseline is None) != (args.exact is None):
        p.error("--baseline and --exact must be supplied together")
    for key in ("bin", "output", "pvr", "baseline", "exact"):
        if getattr(args, key):
            setattr(args, key, getattr(args, key).resolve())
    if args.output in (args.baseline, args.exact):
        p.error("use a separate output root")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    args.output.mkdir(parents=True, exist_ok=True)
    cohort = (ROOT / "tests/sascha90.txt").read_text().split()
    names = (
        [n for n in (args.only or cohort) if n in cohort and n != "renderheadless"]
        if args.fresh
        else list(dict.fromkeys(eligible(args)))
    )
    if not names:
        p.error("no eligible Sascha controls")
    if not args.only:
        # Keep the original exclusion list explicit; no commands are run for it.
        for name in set(NAMES) - set(names):
            cache = args.output / name / "reference.json"
            if not cache.exists():
                cache.parent.mkdir(exist_ok=True)
                cache.write_text('{"status":"excluded","reason":"outside presented control set"}\n')
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = dict(zip(names, pool.map(lambda name: capture(args, name), names), strict=True))
    totals = Counter(row["status"] for row in rows.values())
    report = {
        "mode": "PVRCarbon recorder live vs native RGBA8 first present",
        "count": len(rows),
        "status": totals,
        "samples": rows,
    }
    (args.output / "record_rgba.json").write_text(json.dumps(report, indent=2) + "\n")
    print(totals)
    return int(totals["control"] != len(names))


if __name__ == "__main__":
    sys.exit(main())
