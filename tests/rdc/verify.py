#!/usr/bin/env python3
"""Validate MTKCarbon convert and trim against six independent Vulkan RDCs.

Use an input directory produced by tests/rdc/capture.sh. Each capture has
one frame. Build MTKCarbon and tests/rgba and select Mesa lavapipe first.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bitexact import difference, digest, fingerprint, image, run
from verify_trim import CLI, SCENE, native, replay, split, submitted


def references(args, full):
    report = json.loads((args.inputs / "reference.json").read_text())
    if not report.get("passed") or len(report["captures"]) != 6:
        raise ValueError("expected six verified RenderDoc captures")
    controls = [split(args.inputs / f"control0{i}.rgba", 6) for i in range(4)]
    for frame, capture in enumerate(report["captures"]):
        name = f"all_frame{frame}.rdc"
        if (
            capture["frame"] != frame
            or capture["capture"] != name
            or capture["sha256"] != fingerprint(args.inputs / name)
        ):
            raise ValueError(f"capture mismatch for {name}")
        events = capture["readbacks"]
        if [e["kind"] for e in events] != ["draw"] * 4 + ["present"]:
            raise ValueError(f"unexpected action list for {name}")
        for i, event in enumerate(events):
            pixels = image(args.inputs / event["output"])
            if (
                event["different_bits"]
                or digest(pixels) != event["rgba8_sha256"]
                or controls[min(i, 3)][frame] != pixels
                or (i == 4 and pixels != full[frame])
            ):
                raise ValueError(f"independent RenderDoc reference failed for {name}")
    return report


def case(args, record, kind, full, control):
    source = args.inputs / record["capture"]
    frame = record["frame"]
    cut = kind == "trim"
    folder = args.output / f"{kind}_{frame}"
    folder.mkdir()
    trace = folder / "output.pvrcbn"
    selection = [1, 2] if cut else [0, 1, 2, 3]
    expected = (control if cut else full)[frame]
    options = ["--rdc-python", args.rdc_python]
    if cut:
        options += ["--frame", "0", "--draws", "1-2"]
    result = json.loads(run(args, folder, "export", [CLI, kind, source, *options, "-o", trace]))
    info = result["result"]
    if (
        result["frames"] != 1
        or result["frame_range"] != [0, 0]
        or result["draw_range"] != ([1, 2] if cut else None)
        or result["bytes"] != trace.stat().st_size
        or info["frame_sha256"] != [digest(expected)]
        or info["source_frame_sha256"] != [digest(full[frame])]
        or info["source_frame"] != frame
        or info["present_event"] != record["readbacks"][-1]["event"]
    ):
        raise ValueError(f"{folder}: inconsistent CLI result")
    # Inspect the executed commands as well as the pixels. Repeating an
    # opaque draw can leave identical pixels but must fail this test.
    frames = submitted(args, folder, trace)
    pattern = [(20 + 40 * i, 30 + 6 * ((frame + 2 * i) % 6)) for i in selection]
    if frames != [pattern]:
        raise ValueError(f"{folder}: wrong submitted draw positions {frames!r}")
    players = {}
    for name, (pixels,) in replay(args, folder, trace, 1).items():
        players[name] = {"sha256": digest(pixels), "difference": difference(expected, pixels)}
    passed = all(data["difference"]["bits"] == 0 for data in players.values())
    print(folder.name, "PASS" if passed else "FAIL", "draws", len(frames[0]), flush=True)
    return {
        "source": record["capture"],
        "animation_frame": frame,
        "operation": kind,
        "local_frame": 0,
        "draws": selection,
        "source_draw_events": [record["readbacks"][i]["event"] for i in selection],
        "submitted_draw_positions": frames[0],
        "backend": info["backend"],
        "source_present_event": info["present_event"],
        "source_rgba8_sha256": info["source_frame_sha256"][0],
        "output": str(trace.relative_to(args.output)),
        "bytes": trace.stat().st_size,
        "sha256": fingerprint(trace),
        "native_rgba8_sha256": digest(expected),
        "players": players,
        "passed": passed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ
    )
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--rdc-python", default="python3.11")
    args = parser.parse_args()
    for name in ("inputs", "output", "pvr"):
        setattr(args, name, getattr(args, name).resolve())
    args.output.mkdir(parents=True)
    full, control = native(args)
    sources = references(args, full)
    checks = [
        case(args, capture, kind, full, control)
        for capture in sources["captures"]
        for kind in ("convert", "trim")
    ]
    report = {
        "fixture": "tests/trim_scene.cpp",
        "fixture_sha256": fingerprint(SCENE),
        "format": "160x90 RGBA8 including alpha, top row first",
        "indexing": "Each RDC contains one local frame 0. Draw ranges are zero-based inclusive.",
        "renderdoc": sources["renderdoc"],
        "inputs_sha256": {c["capture"]: c["sha256"] for c in sources["captures"]},
        "renderdoc_readbacks_verified": sum(len(c["readbacks"]) for c in sources["captures"]),
        "frames_per_player": len(checks),
        "checks": checks,
        "passed": all(row["passed"] for row in checks),
    }
    (args.output / "rdc.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
