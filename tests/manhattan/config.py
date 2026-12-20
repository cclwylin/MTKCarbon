"""Launch GFXBench Manhattan 3.0 or 3.1 on a native-size EGL pbuffer.

Apply time.patch and the EGL patch before compiling the Linux GLES host.
Capture stdout and stderr together. The up-front loading logo uses the
original glFlush operation and does not add a scene presentation.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

TESTS = {"30": "gl_manhattan", "31": "gl_manhattan31"}
STEP_MS = 1000
WARMUP = 0


def deploy(package: Path, source: Path) -> None:
    """Link both scenes, shared resources, shaders and test descriptions."""
    package = Path(package).resolve()
    source = Path(source).resolve()
    data = source / "gfxbench-data40/data/gfx"
    resources = source / "gfxbench40/resources"
    paths = {f"data/gfx/{n}": data / n for n in ("common", "manhattan", "manhattan31")}
    for subdir in ("shaders.20", "shaders.30", "shaders.31", "common.31"):
        relative = f"data/gfx/shaders_40/{subdir}"
        paths[relative] = resources / relative
    for test in TESTS.values():
        paths[f"config/{test}.json"] = resources / f"gfxbench_gl/config/{test}.json"
    for relative, original in paths.items():
        if not original.exists():
            raise FileNotFoundError(original)
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            if target.resolve() == original:
                continue
            # CMake can already have installed the shader and JSON files.
            files = original.rglob("*") if original.is_dir() else [original]
            for src in files:
                if src.is_file() and (target / src.relative_to(original)).read_bytes() != src.read_bytes():
                    raise ValueError(f"different installed asset: {src}")
            continue
        target.symlink_to(os.path.relpath(original, target.parent), target_is_directory=original.is_dir())


def _test(version, frames):
    if type(frames) is not int or not 1 <= frames <= 60:
        raise ValueError("expected 1 to 60 scene frames")
    if str(version) not in TESTS:
        raise ValueError("use 30 for Manhattan 3.0 or 31 for Manhattan 3.1")
    return TESTS[str(version)]


def command(package: Path, version, width=160, height=90, frames=60) -> list[str]:
    """Return argv for the on-screen path with an EGL pixel buffer surface."""
    package = Path(package).resolve()
    test = _test(version, frames)
    if any(type(n) is not int or not 1 <= n <= 8192 for n in (width, height)):
        raise ValueError("invalid surface dimensions")
    return [
        str(package / "bin/testfw_app"), "-b", str(package) + "/",
        "--gfx", "eglpb", "--gl_api", "gles", "--fullscreen", "0", "-t", test,
        "-w", str(width), "-h", str(height), "--es", "texture_type=DXT1",
        "--ei", "start_animation_time=0", "--ei", f"frame_step_time={STEP_MS}",
        "--ei", f"max_rendered_frames={frames}",
    ]


def verify(log: Path, version, frames=60) -> list[int]:
    """Check engine time before Animate and the scene index after each swap."""
    test = _test(version, frames)
    text = Path(log).read_text(errors="replace")
    events = re.findall(r"MTK_MANHATTAN_.*", text)
    if len(events) != 1 + 2 * frames or events[0] != "MTK_MANHATTAN_LOADING":
        raise ValueError(f"{log}: expected a loading marker and {frames} scene/present pairs, "
                         f"found {len(events)} markers")
    times = []
    for i in range(frames):
        scene, present = events[1 + 2 * i:3 + 2 * i]
        ms = i * STEP_MS
        if (scene != f"MTK_MANHATTAN_SCENE time_ms={ms}" or
                present != f"MTK_MANHATTAN_PRESENT count={i + 1} time_ms={ms}"):
            raise ValueError(f"{log}: unexpected markers for frame {i}: {scene!r}, {present!r}")
        times.append(int(scene.split("=")[-1]))

    start = list(re.finditer(r"\[INFO\s*\]:\s*(?=\{)", text))
    if len(start) != 1:
        raise ValueError(f"{log}: expected exactly one benchmark report")
    report, end = json.JSONDecoder().raw_decode(text, start[0].end())
    rows = report.get("results", [])
    expected = {f"{test}_fps", f"{test}_time"}
    if (report.get("test_id") != test or len(rows) != 2 or
            {r.get("result_id") for r in rows} != expected or
            f"Test ended ({test})" not in text[end:]):
        raise ValueError(f"{log}: incomplete benchmark results for {test}")
    settings = dict(texture_type="DXT1", screenmode=0, start_animation_time=0,
                    frame_step_time=STEP_MS, max_rendered_frames=frames)
    for result in rows:
        raw = result.get("desc", {}).get("raw_config", {})
        if (result.get("status") != "OK" or result.get("test_id") != test or
                result.get("gfx_result", {}).get("frame_count") != frames or
                any(raw.get(key) != value for key, value in settings.items())):
            raise ValueError(f"{log}: unexpected settings or unsuccessful {test} run")
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("version", choices=TESTS, nargs="?")
    parser.add_argument("log", type=Path, nargs="?")
    parser.add_argument("--deploy", type=Path, metavar="GFXBENCH_SOURCE")
    parser.add_argument("--frames", type=int, default=60)
    args = parser.parse_args()
    if args.deploy:
        deploy(args.package, args.deploy)
        if args.version is None:
            return
    if args.log is None:
        parser.error("provide a version and new log path to run the benchmark")
    argv = command(args.package, args.version, frames=args.frames)
    with args.log.open("xb") as log:
        subprocess.run(argv, check=True, stdout=log, stderr=subprocess.STDOUT)
    print(verify(args.log, args.version, args.frames))


if __name__ == "__main__":
    main()
