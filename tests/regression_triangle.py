#!/usr/bin/env python3
"""Independent triangle profiles and a source-assisted single-draw A/B test."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from PIL import Image

from sascha_suite import ROOT, app, invoke, original_player, picture

CLI = ROOT / "MTKCarbon"


def rgba(path):
    with Image.open(path) as image:
        if image.size != (160, 90):
            raise ValueError("expected 160x90")
        return image.convert("RGBA").tobytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin", type=Path)
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    args = parser.parse_args()
    args.bin = args.bin.resolve()
    args.pvr = args.pvr.resolve()
    work = args.output.resolve()
    work.mkdir(parents=True)
    os.environ.pop("MTK_TRIANGLE_DROP_DRAW", None)
    program = app(args, "triangle")
    base = work / "reference.pvrcbn"
    invoke(
        work,
        "reference",
        program,
        VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon",
        VK_LAYER_PATH=args.pvr / "Recorder/Vk/Linux_x86_64",
        PVRCARBON_filename=base,
        PVRCARBON_frame_grab_enable="false",
        PVRCARBON_memory_tracking_mode="compare",
    )
    original_player(args, work, base, "oracle")
    oracle = rgba(work / "oracle_0.png")
    background = bytes((0, 0, 51, 255)) * (160 * 90)
    if oracle == background:
        raise RuntimeError("empty reference frame")

    rows = []

    def compare(name, mode, actual, expected):
        differences = sum(x != y for x, y in zip(actual, expected, strict=True))
        rows.append(
            dict(
                test=name,
                mode=mode,
                passed=differences == 0,
                bytes=len(actual),
                different_bytes=differences,
                expected_sha256=hashlib.sha256(expected).hexdigest(),
                actual_sha256=hashlib.sha256(actual).hexdigest(),
            )
        )
        print(name, differences, "different bytes")

    def mtk_replay(src, name):
        output = work / (name + ".rgba")
        invoke(work, name, [CLI, "play", src, "-o", output])
        return output.read_bytes()

    compare("PVRCarbon_to_MTKCarbon", "standalone", mtk_replay(base, "play"), oracle)
    for name, drop in [("triangle", False), ("no_draw", True)]:
        target = work / (name + ".pvrcbn")
        # These calls accept no source trace as input. The layer samples
        # buffers, matrices, shader bytecode and draw parameters from a live run.
        invoke(
            work,
            "record_" + name,
            [CLI, "record", "--profile", "triangle", "-o", target, "--", *program],
            **({"MTK_TRIANGLE_DROP_DRAW": "1"} if drop else {}),
        )
        original_player(args, work, target, name)
        expected = background if drop else oracle
        compare("MTKCarbon_to_PVRCarbon_" + name, "standalone", rgba(work / (name + "_0.png")), expected)
        compare(
            "MTKCarbon_to_MTKCarbon_" + name, "standalone", mtk_replay(target, "play_" + name), expected
        )

    # Apply a draw-count change to an existing trace as a separate experiment.
    if os.getenv("SHOT"):
        trace = work / "differential.pvrcbn"
        log = work / "assisted.json"
        result = invoke(
            work,
            "edit",
            [
                CLI,
                "sascha",
                "record",
                base,
                "-o",
                trace,
                "--drop-draw",
                "--shot",
                os.environ["SHOT"],
                "--",
                *program,
            ],
        )
        if json.loads(result.strip().splitlines()[-1])["changed_commands"] != 1:
            raise RuntimeError("expected a changed draw")
        # No drop switch on either player. Both must consume the change from the trace.
        invoke(
            work,
            "read_edit",
            [CLI, "sascha", "play", trace, "-o", log, "--shot", os.environ["SHOT"], "--", *program],
        )
        original_player(args, work, trace, "edited")
        for test, path in [
            ("edit_record", Path(str(trace) + ".ppm")),
            ("edit_play", Path(str(log) + ".ppm")),
            ("edit_vendor", work / "edited_0.png"),
        ]:
            compare(test, "source-assisted", picture(path), bytes((0, 0, 51)) * (160 * 90))
    (work / "triangle.json").write_text(json.dumps(rows, indent=2) + "\n")
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    sys.exit(main())
