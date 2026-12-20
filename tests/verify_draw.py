#!/usr/bin/env python3
"""Replay each contiguous draw selection of the six-frame headless Vulkan scene.

Use Mesa lavapipe and GFXReconstruct 0.9.18 on Linux. Requires Pillow, the
Vulkan headers and loader, glslangValidator, liblz4.so.1 and a C++17 compiler.

    make -C tests/rgba
    python3 tests/verify_draw.py --gfx-root /path/to/usr -o reports/trim-draw.json

GFXROOT can instead name the prefix containing bin/, lib/ and share/vulkan/.
Frame and draw indices in the JSON are zero-based and inclusive.
"""

import argparse
import itertools
import json
import os
import re
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import gfx_draw
import trim

SCENE = ROOT / "tests/trim_scene.cpp"
SIZE = 160, 90
BYTES = SIZE[0] * SIZE[1] * 4
FRAMES = 6
RANGES = list(itertools.combinations_with_replacement(range(4), 2))


def digest(data):
    return sha256(data).hexdigest()


def verify(args, work):
    env = trim.env_for(args.gfx_root)

    def command(argv, settings=env):
        return trim.command(argv, work, settings, args.timeout)

    def capture(label, command_line, compression, frame=None):
        settings = dict(
            env,
            VK_INSTANCE_LAYERS=trim.GFX,
            GFXRECON_CAPTURE_FILE=str(work / f"{label}.gfxr"),
            GFXRECON_CAPTURE_FILE_TIMESTAMP="false",
            GFXRECON_CAPTURE_COMPRESSION_TYPE=compression,
        )
        if env.get("GFXLAYER"):
            settings["VK_LAYER_PATH"] = env["GFXLAYER"]
        if frame is not None:
            settings["GFXRECON_CAPTURE_FRAMES"] = str(frame + 1)
        command(command_line, settings)
        (path,) = work.glob(f"{label}*.gfxr")
        text = command(["gfxrecon-info", path])
        compressed = re.search(r"Compression format:\s*(\w+)", text)
        frames = re.search(r"Total frames:\s*(\d+)", text)
        expected = FRAMES if frame is None else 1
        if (
            not compressed
            or compressed[1].upper() != compression
            or not frames
            or int(frames[1]) != expected
        ):
            raise ValueError(f"unexpected compression or frame count in {path.name}")
        return path

    def rgba(label, argv, n):
        raw = work / f"{label}.rgba"
        command(argv, trim.observe(env, raw, n))
        data = raw.read_bytes()
        if len(data) != n * BYTES:
            raise ValueError(f"wrong readback size for {label}")
        return data

    scene = work / "scene"
    command(["bash", SCENE, scene])
    # Change the draw loop in the application before any recording takes place.
    controls = {}
    for first, last in RANGES:
        raw = rgba(f"native{first}{last}", [scene, str(first), str(last)], FRAMES)
        for f in range(FRAMES):
            controls[f, first, last] = raw[BYTES * f : BYTES * (f + 1)]
    if len(set(controls.values())) != len(controls):
        raise ValueError("expected 60 distinct native images")

    source = capture("source", [scene], "LZ4")
    driver = env.get("VK_DRIVER_FILES", env.get("VK_ICD_FILENAMES", ""))
    untrimmed = rgba("full", trim.gfx_replay(source), FRAMES)
    if untrimmed != b"".join(controls[f, 0, 3] for f in range(FRAMES)):
        raise ValueError("full GFXReconstruct replay failed the native check")
    rows = []
    for compression, f in itertools.product(("NONE", "LZ4"), range(FRAMES)):
        stage = capture(f"frame{f}_{compression}", trim.gfx_replay(source), compression, f)
        for first, last in RANGES:
            label = f"{compression}_{f}_{first}_{last}"
            path = work / (label + ".gfxr")
            stats = gfx_draw.filter_draws(stage, path, first, last)
            if stats["draws"] != 4 or stats["removed_blocks"] != 4 - (last - first + 1):
                raise ValueError(f"wrong draw selection in {label}: {stats}")
            if (first, last) == (0, 3) and path.read_bytes() != stage.read_bytes():
                raise ValueError("full selection changed the capture")
            screenshots = work / label
            screenshots.mkdir()
            replay = rgba(
                label,
                [
                    "gfxrecon-replay",
                    "--wsi",
                    "headless",
                    "--screenshot-all",
                    "--screenshot-dir",
                    screenshots,
                    path,
                ],
                1,
            )
            (bmp,) = screenshots.glob("*.bmp")
            with Image.open(bmp) as image:
                if image.size != SIZE:
                    raise ValueError(f"wrong screenshot dimensions for {label}")
                rgb = image.convert("RGB").tobytes()
            expected = controls[f, first, last]
            native_rgb = Image.frombytes("RGBA", SIZE, expected).convert("RGB").tobytes()
            if replay != expected or rgb != native_rgb:
                raise ValueError(f"readback or screenshot mismatch for {label}")
            rows.append(
                {
                    "frame": f,
                    "first": first,
                    "last": last,
                    "compression": compression,
                    "kept": stats["kept"],
                    "native_rgba_sha256": digest(expected),
                    "replay_rgba_sha256": digest(replay),
                    "screenshot_rgb_sha256": digest(rgb),
                }
            )
    return {
        "fixture": "tests/trim_scene.cpp",
        "fixture_sha256": digest(SCENE.read_bytes()),
        "icd_files": [Path(entry).name for entry in driver.split(os.pathsep) if entry],
        "version": command(["gfxrecon-replay", "--version"]).strip().splitlines(),
        "indexing": "Zero-based frames and inclusive draw ranges. Each submitted draw call counts once.",
        "comparison": "Byte equality of native and replay RGBA8 readbacks, including alpha. "
        "The separate BMP check compares decoded RGB8 only.",
        "dimensions": SIZE,
        "source_frames": FRAMES,
        "draws_per_frame": 4,
        "ranges": len(RANGES),
        "distinct_native_images": len(controls),
        "checked": len(rows),
        "rgba_matches": len(rows),
        "screenshot_rgb_matches": len(rows),
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gfx-root", type=Path, default=os.getenv("GFXROOT"))
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        report = verify(args, Path(folder))
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{report['checked']} selections matched native RGBA8 and BMP RGB8")


if __name__ == "__main__":
    main()
