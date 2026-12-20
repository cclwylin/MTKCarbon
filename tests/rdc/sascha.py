#!/usr/bin/env python3
"""Verify whole-frame RDC conversion with unmodified Sascha Vulkan examples."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bitexact import FLAGS, ROOT, difference, digest, fingerprint, image, run
from verify_trim import CLI, replay


def sample(args, name, trigger):
    work = args.output / name
    work.mkdir()
    program = [args.bin / name, *FLAGS]
    reference = work / "native.rgba"
    run(
        args,
        work,
        "native",
        program,
        VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba",
        VK_LAYER_PATH=ROOT / "tests/rgba",
        MTK_RGBA=reference,
    )
    expected = image(reference)
    run(
        args,
        work,
        "capture",
        ["renderdoccmd", "capture", "-w", "-c", work / name, *program],
        LD_PRELOAD=trigger,
    )
    source = work / f"{name}_frame0.rdc"
    trace = work / f"{name}.pvrcbn"
    command = [CLI, "convert", source, "-o", trace, "--rdc-python", args.rdc_python]
    info = json.loads(run(args, work, "export", command))["result"]
    for key in ("source_frame_sha256", "frame_sha256"):
        if info[key] != [digest(expected)]:
            raise ValueError(f"{name} export disagrees with native program ({key})")
    players = {}
    for player, (pixels,) in replay(args, work, trace, 1).items():
        players[player] = {"sha256": digest(pixels), "difference": difference(expected, pixels)}
    passed = all(p["difference"]["bits"] == 0 for p in players.values())
    print(name, "PASS" if passed else "FAIL", flush=True)
    return {
        "program": name,
        "binary_sha256": fingerprint(program[0]),
        "input_sha256": fingerprint(source),
        "renderdoc": info["renderdoc"],
        "source_frame": info["source_frame"],
        "source_present_event": info["present_event"],
        "backend": info["backend"],
        "output_sha256": fingerprint(trace),
        "output_bytes": trace.stat().st_size,
        "native_rgba8_sha256": digest(expected),
        "renderdoc_rgba8_sha256": info["source_frame_sha256"][0],
        "players": players,
        "passed": passed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin", type=Path, help="headless Sascha binary directory")
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ
    )
    parser.add_argument("--rdc-python", default="python3.11")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    for name in ("output", "bin", "pvr"):
        setattr(args, name, getattr(args, name).resolve())
    args.output.mkdir(parents=True)
    with TemporaryDirectory() as tmp:
        trigger = Path(tmp) / "trigger.so"
        run(
            args,
            args.output,
            "build",
            [
                os.getenv("CC", "cc"),
                "-O2",
                "-fPIC",
                "-shared",
                "-DRDC_FRAME_COUNT=1",
                "-I",
                Path(os.getenv("RDCROOT", "/usr")) / "include",
                Path(__file__).resolve().with_name("trigger.c"),
                "-o",
                trigger,
                "-ldl",
            ],
        )
        checks = [sample(args, name, trigger) for name in ("triangle", "texture")]
    report = {
        "arguments": FLAGS,
        "format": "160x90 RGBA8 including alpha",
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }
    (args.output / "rdc-sascha.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
