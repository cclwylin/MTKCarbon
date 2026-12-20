#!/usr/bin/env python3
"""Verify dEQP GLES2 color renderbuffer reads beyond the 160x90 pbuffer.

Use SUITE PVR WORK to collect fresh evidence, or --checkpoints DIR to
audit the same named results in the running GLES sweep. The output is JSON.
"""

import argparse
import gzip
import json
from pathlib import Path

from gles_coverage import cross, library

PREFIX = "dEQP-GLES2.functional.fbo.render."
CASES = [
    PREFIX + test + ".rbo_" + fmt + suffix
    for fmt in ("rgb565", "rgb5_a1", "rgba4", "bgra")
    for test, suffix in (
        ("color_clear", ""),
        ("color_clear", "_stencil_index8"),
        ("color_clear", "_depth_component16"),
        ("stencil_clear", "_stencil_index8"),
    )
]
STAGES = ("reference", "mtk_play", "mtk_live", "pvr_play")


def check(row):
    """Equal byte counts alone cannot tell whether a different region was read."""
    if row.get("cross") != "Both" or row.get("images") != 1:
        return "missing bidirectional match"
    if row.get("pvr_play_full_sha256"):
        return "unexpected pbuffer fallback"
    for stage in STAGES:
        key = "rectangles" if stage == "reference" else stage + "_rectangles"
        if [tuple(v) for v in row.get(key, [])] != [(0, 0, 128, 128)]:
            return "incorrect or missing rectangle for " + stage
    hashes = [row.get(k + "_sha256") for k in STAGES]
    if not all(hashes) or len(set(hashes)) != 1:
        return "inconsistent readback hashes"
    return ""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("suite", "pvr", "work"):
        p.add_argument(key, type=Path, nargs="?")
    p.add_argument("--checkpoints", type=Path)
    p.add_argument("--timeout", type=float, default=45)
    args = p.parse_args()
    inputs = (args.suite, args.pvr, args.work)
    if args.checkpoints:
        if any(inputs):
            p.error("choose a fresh test or existing checkpoints")
        rows = {}
        for path in sorted((args.checkpoints / "batches").glob("*.json.gz")):
            with gzip.open(path, "rt") as stream:
                for row in json.load(stream):
                    if row["name"] in CASES:
                        if row["name"] in rows:
                            raise ValueError("duplicate checkpoint " + row["name"])
                        rows[row["name"]] = row
    else:
        if not all(inputs):
            p.error("provide SUITE PVR WORK for fresh tests")
        args.suite, args.pvr, args.work = (v.resolve() for v in inputs)
        args.work.mkdir(parents=True, exist_ok=True)
        args.egl = library("libEGL.so.1", "eglGetDisplay")
        args.gles = library("libGLESv2.so.2", "glReadPixels")
        rows = {n: cross(args, n) for n in CASES}
    failures = {n: err for n in CASES if (err := check(rows.get(n, {})))}
    print(
        json.dumps(
            {
                "count": len(CASES),
                "failures": failures,
                "cases": [rows[n] for n in CASES if n in rows],
            },
            indent=2,
        )
    )
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
