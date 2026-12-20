#!/usr/bin/env python3.11
"""Read the Kites fixture's draw and present outputs from RenderDoc on Mesa.

The native controls come from an independent program run. They are optional
for extracting images, required for claiming the bit-exact test passed.
"""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import renderdoc as rd


def rgba(controller, resource):
    tex = next(t for t in controller.GetTextures() if t.resourceId == resource)
    fmt = tex.format.Name()
    if (tex.width, tex.height) != (160, 90) or fmt not in {"B8G8R8A8_UNORM", "R8G8B8A8_UNORM"}:
        raise ValueError(f"Unexpected fixture texture {tex.width}x{tex.height} {fmt}")
    data = bytearray(controller.GetTextureData(resource, rd.Subresource()))
    if len(data) != 160 * 90 * 4:
        raise ValueError(f"Unexpected pixel byte count {len(data)}")
    if fmt == "B8G8R8A8_UNORM":
        data[::4], data[2::4] = data[2::4], data[::4]
    return data, fmt


def readback(controller, path, args):
    frame = controller.GetFrameInfo().frameNumber
    actions = controller.GetRootActions()
    draws = [a for a in actions if a.flags & rd.ActionFlags.Drawcall]
    presents = [a for a in actions if a.flags & rd.ActionFlags.Present]
    if frame not in range(6) or len(draws) != 4 or len(presents) != 1:
        raise ValueError(f"Unexpected fixture actions in {path.name}")
    report = {
        "capture": path.name,
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "frame": frame,
        "readbacks": [],
    }
    for i, action in enumerate(draws + presents):
        controller.SetFrameEvent(action.eventId, True)
        present = i == 4
        resource = action.copyDestination if present else action.outputs[0]
        pixels, fmt = rgba(controller, resource)
        suffix = "" if present else f"_draw{action.eventId}"
        dest = args.output / f"{path.stem}{suffix}.rgba"
        with dest.open("xb") as f:
            f.write(pixels)
        row = {
            "event": action.eventId,
            "kind": "present" if present else "draw",
            "texture": str(resource),
            "format": fmt,
            "output": dest.name,
            "rgba8_sha256": sha256(pixels).hexdigest(),
        }
        if args.native_dir:
            # Rendering the first i+1 draws in the application yields the
            # state immediately after draw i, including the original clear.
            control = args.native_dir / f"control0{min(i, 3)}.rgba"
            native = control.read_bytes()
            size = len(pixels)
            if len(native) != 6 * size:
                raise ValueError(f"Expected six frames in {control}")
            expected = native[frame * size : (frame + 1) * size]
            row["native"] = control.name
            row["different_bits"] = sum(
                (a ^ b).bit_count() for a, b in zip(pixels, expected, strict=True)
            )
        report["readbacks"].append(row)
    return report


def replay(path, args):
    capture = rd.OpenCaptureFile()
    try:
        status = capture.OpenFile(str(path), "", None)
        if status != rd.ResultCode.Succeeded:
            raise RuntimeError(f"Could not load {path}: {status}")
        status, controller = capture.OpenCapture(rd.ReplayOptions(), None)
        if status != rd.ResultCode.Succeeded:
            raise RuntimeError(f"Could not replay {path}: {status}")
        try:
            return readback(controller, path, args)
        finally:
            controller.Shutdown()
    finally:
        capture.Shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path, nargs="+")
    parser.add_argument("--native-dir", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True)
    rd.InitialiseReplay(rd.GlobalEnvironment(), [])
    try:
        rows = [replay(path, args) for path in args.captures]
    finally:
        rd.ShutdownReplay()
    report = {"renderdoc": rd.GetVersionString(), "captures": rows}
    if args.native_dir:
        report["passed"] = all(
            row["different_bits"] == 0 for capture in rows for row in capture["readbacks"]
        )
    dest = args.output / "reference.json"
    with dest.open("x") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    if report.get("passed") is False:
        raise SystemExit(f"Readback mismatch, see {dest}")
    print(dest)


if __name__ == "__main__":
    main()
