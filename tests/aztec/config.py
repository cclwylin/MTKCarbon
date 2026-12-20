"""GFXBench 5 Aztec Ruins Normal launch and scene-clock checks on Linux.

Apply time.patch at the GFXBench source root before building. Capture both
stdout and stderr from the native or recorded application. The animation
clock is verified independently from replay and pixel comparisons.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

TEST = "vulkan_5_normal"
STEP_MS = 1000
WARMUP = 1
# Use the sample values from gfxb_scene5_init.cpp. Auto-tuning uses elapsed
# time, which could select different shaders during otherwise identical runs.
WORKGROUPS = (
    ("mb_neighbor_max", "motion blur neighbor max", 8),
    ("mb_tile_max", "motion blur tilemax", 16),
    ("gi_gen_sh", "generate sh", 128),
)


def deploy(package: Path, source: Path) -> None:
    """Link the DXT5 scene (including shared high-tier assets) and shader tree."""
    package = Path(package).resolve()
    source = Path(source).resolve()
    data = source / "gfxbench-data50/data/gfx"
    gfx = source / "gfxbench50"
    paths = {
        "data/gfx/scene5_normal": data / "scene5_normal",
        "data/gfx/scene5_high": data / "scene5_high",
        "data/gfx/shaders": gfx / "shaders",
        f"config/{TEST}.json": gfx / f"resources/gfxbench_vulkan/5.1/config/{TEST}.json",
    }
    for relative, original in paths.items():
        if not original.exists():
            raise FileNotFoundError(original)
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            if target.resolve() == original:
                continue
            # Some upstream configurations install shaders and JSON directly.
            files = original.rglob("*") if original.is_dir() else [original]
            for src in files:
                if (
                    src.is_file()
                    and (target / src.relative_to(original)).read_bytes() != src.read_bytes()
                ):
                    raise ValueError(f"different installed asset: {src}")
            continue
        target.symlink_to(
            os.path.relpath(original, target.parent), target_is_directory=original.is_dir()
        )


def _check_frames(frames):
    if type(frames) is not int or not 1 <= frames <= 60:
        raise ValueError("expected 1 to 60 scene frames")


def command(package: Path, width=160, height=90, frames=60) -> list[str]:
    """Return argv. The package contains bin/testfw_app, config, data and plugins."""
    package = Path(package).resolve()
    _check_frames(frames)
    if any(type(n) is not int or not 1 <= n <= 8192 for n in (width, height)):
        raise ValueError("invalid window dimensions")
    return [
        str(package / "bin/testfw_app"),
        "-b",
        str(package) + "/",
        "--gfx",
        "xcb_vulkan",
        "--fullscreen",
        "0",
        "-t",
        TEST,
        "-w",
        str(width),
        "-h",
        str(height),
        "--es",
        "texture_type=DXT5",
        "--es",
        "wg_sizes=" + ",".join(f"{key} {n}" for key, _, n in WORKGROUPS),
        "--ei",
        "start_animation_time=0",
        "--ei",
        f"frame_step_time={STEP_MS}",
        "--ei",
        f"max_rendered_frames={frames}",
    ]


def verify(log: Path, frames=60) -> list[int]:
    """Require exactly one warmup and matching scene/present markers in order."""
    _check_frames(frames)
    times = []
    text = Path(log).read_text(errors="replace")
    events = re.findall(r"MTK_AZTEC_.*", text)
    if len(events) != WARMUP + 2 * frames or events[0] != "MTK_AZTEC_WARMUP":
        raise ValueError(
            f"{log}: expected one warmup and {frames} scene/present pairs, found {len(events)} markers"
        )
    for i in range(frames):
        pos = WARMUP + 2 * i
        scene, present = events[pos : pos + 2]
        ms = i * STEP_MS
        if (
            scene != f"MTK_AZTEC_SCENE time_ms={ms}"
            or present != f"MTK_AZTEC_PRESENT frame={i} time_ms={ms}"
        ):
            raise ValueError(f"{log}: unexpected markers for frame {i}: {scene!r}, {present!r}")
        times.append(int(scene.split("=")[-1]))
    # The stderr warmup marker can interrupt a buffered stdout line.
    output = text.replace("MTK_AZTEC_WARMUP\n", "")
    for _, label, size in WORKGROUPS:
        pattern = rf"{label} workgroup size manually set to (\d+)"
        if re.findall(pattern, output) != [str(size)]:
            raise ValueError(f"{log}: missing or incorrect {label} workgroup size")

    # Parse the application's result object. A zero exit code alone can
    # also mean that the requested configuration was missing.
    start = list(re.finditer(r"\[INFO\s*\]:\s*(?=\{)", output))
    if len(start) != 1:
        raise ValueError(f"{log}: expected exactly one benchmark report")
    report, end = json.JSONDecoder().raw_decode(output, start[0].end())
    rows = report.get("results", [])
    if report.get("test_id") != TEST or len(rows) != 1:
        raise ValueError(f"{log}: expected a single {TEST} result")
    result = rows[0]
    if (
        result.get("status") != "OK"
        or result.get("test_id") != TEST
        or result.get("gfx_result", {}).get("frame_count") != frames
        or f"Test ended ({TEST})" not in output[end:]
    ):
        raise ValueError(f"{log}: incomplete or unsuccessful {TEST} run")
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("log", type=Path, nargs="?")
    parser.add_argument("--deploy", type=Path, metavar="GFXBENCH_SOURCE")
    parser.add_argument("--frames", type=int, default=60)
    parser.add_argument("--width", type=int, default=160)
    parser.add_argument("--height", type=int, default=90)
    args = parser.parse_args()
    if args.deploy:
        deploy(args.package, args.deploy)
        if args.log is None:
            return
    if args.log is None:
        parser.error("provide a new log path to run the benchmark")
    argv = command(args.package, args.width, args.height, args.frames)
    with args.log.open("xb") as log:
        subprocess.run(argv, check=True, stdout=log, stderr=subprocess.STDOUT)
    print(verify(args.log, args.frames))


if __name__ == "__main__":
    main()
