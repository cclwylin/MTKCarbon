#!/usr/bin/env python3
"""Exercise convert/trim on three Vulkan recordings of the same six presents.

Build MTKCarbon and tests/rgba first. Set PVR and GFXROOT to the installed
tool prefixes, select lavapipe, then run python3 tests/verify_trim.py NEW_DIR.
Use --inputs DIR to use prior scene.gfxr, scene.pvrcbn and original.pvrcbn
captures. Both ground truths always come from new, unrecorded application runs.
"""

import argparse
import json
import os
import re
import struct
from pathlib import Path

from bitexact import ROOT, difference, digest, fingerprint, image, run
from verify_snapshot_trim import verify_shader_roi

SCENE = ROOT / "tests/trim_scene.cpp"
CLI = ROOT / "MTKCarbon"
BYTES = 160 * 90 * 4
SOURCES = {"gfx": "scene.gfxr", "mtk": "scene.pvrcbn", "pvr": "original.pvrcbn"}


def split(path, count):
    data = path.read_bytes()
    if len(data) != BYTES * count:
        raise ValueError(f"{path} does not contain {count} complete 160x90 RGBA8 frames")
    return [data[i : i + BYTES] for i in range(0, len(data), BYTES)]


def native(args):
    folder = args.output
    scene = folder / "scene"
    run(args, folder, "build", ["bash", SCENE, scene])
    references = []
    for label, options in (("native", []), ("control", ["1", "2"])):
        dest = folder / (label + ".rgba")
        run(
            args,
            folder,
            label,
            [scene, *options],
            VK_LAYER_PATH=ROOT / "tests/rgba",
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba",
            MTK_RGBA=dest,
            MTK_RGBA_FRAMES=6,
        )
        frames = split(dest, 6)
        if len(set(frames)) != 6:
            raise ValueError(f"{label} should have six distinct frames")
        references.append(frames)

    # The control omits the two outer kites. Verify both changes and preservation
    # of the center pair without rendering or manufacturing reference pixels here.
    def column(data, i):
        return b"".join(data[y + i * 160 : y + (i + 1) * 160] for y in range(0, BYTES, 640))

    for full, control in zip(*references, strict=True):
        for i in range(4):
            orig, selected = column(full, i), column(control, i)
            blank = full[:4] * (40 * 90)
            if orig == blank or selected != (orig if i in (1, 2) else blank):
                raise ValueError(f"unexpected independent control column {i}")
    return references


def capture(args):
    folder = args.output
    scene = folder / "scene"
    run(
        args,
        folder,
        "gfx_capture",
        [scene],
        VK_LAYER_PATH=args.gfx_root / "share/vulkan/explicit_layer.d",
        VK_INSTANCE_LAYERS="VK_LAYER_LUNARG_gfxreconstruct",
        GFXRECON_CAPTURE_FILE=folder / SOURCES["gfx"],
        GFXRECON_CAPTURE_FILE_TIMESTAMP="false",
    )
    run(
        args,
        folder,
        "mtk_capture",
        [
            CLI,
            "record",
            "--profile",
            "full",
            "--frames",
            "6",
            "-o",
            folder / SOURCES["mtk"],
            "--",
            scene,
        ],
    )
    run(
        args,
        folder,
        "pvr_capture",
        [scene],
        VK_LAYER_PATH=args.pvr / "Recorder/Vk/Linux_x86_64",
        VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon",
        PVRCARBON_frame_grab_enable="false",
        PVRCARBON_filename=folder / SOURCES["pvr"],
    )


def vendor(args, folder, label, command):
    text = run(args, folder, label, command)
    if "File loading has finished (0 errors, 0 warnings)" not in text:
        raise ValueError(f"{folder}/{label}.log: expected a clean vendor load")
    return text


def submitted(args, folder, trace):
    """Decode the fixture via the vendor CLI. A checkpoint may contain old
    command buffers never submitted. Only follow executed six-vertex draws,
    ignoring the GFXReconstruct presenter's own three-vertex blit triangles.
    """
    calls = folder / "calls.txt"
    vendor(
        args,
        folder,
        "inspect",
        [args.pvr / "CLI/Linux_x86_64/PVRCarbonToTxt", "--single-line", f"-o={calls}", trace],
    )
    commands, positions = {}, {}
    frames, pending = [], []
    for line in calls.read_text().splitlines():
        name = line.split(maxsplit=5)[5].split("(", 1)[0]
        if name in ("vkBeginCommandBuffer", "vkCmdDraw", "vkCmdPushConstants"):
            cb = re.search(r"commandBuffer = (0x[0-9a-fA-F]+)", line)[1]
            if name == "vkBeginCommandBuffer":
                commands[cb] = []
                positions.pop(cb, None)
            elif name == "vkCmdPushConstants":
                values = re.search(r"offset = 0, size = 32, pValues -> ([0-9A-Fa-f]{64})", line)
                if values:
                    positions[cb] = struct.unpack_from("<ff", bytes.fromhex(values[1]))
            elif "vertexCount = 6, instanceCount = 1, firstVertex = 0, firstInstance = 0" in line:
                commands[cb].append(positions[cb])
            elif "vertexCount = 3," not in line:
                raise ValueError(f"unexpected fixture draw: {line}")
        elif name == "vkQueueSubmit":
            if not line.endswith("VK_SUCCESS"):
                raise ValueError("failed queue submit")
            for group in re.findall(r"pCommandBuffers -> \[([^\]]*)\]", line):
                for cb in re.findall("0x[0-9a-fA-F]+", group):
                    pending.extend(commands[cb])
        elif name == "vkQueuePresentKHR":
            if not line.endswith("VK_SUCCESS") or not pending:
                raise ValueError("failed present or missing submitted scene draws")
            frames.append(pending)
            pending = []
    if pending:
        raise ValueError("submitted scene draws after final present")
    return frames


def replay(args, folder, trace, n):
    raw = folder / "mtk.rgba"
    run(
        args,
        folder,
        "mtk_play",
        [CLI, "play", "--profile", "full", "--frames", str(n), "-o", raw, trace],
    )
    text = vendor(
        args,
        folder,
        "pvr_play",
        [
            args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
            "--offscreen",
            "--preserve-alpha",
            f"--capture-frames={'0' if n == 1 else f'0-{n - 1}'}",
            f"--capture-frames-path={folder}",
            "--capture-frames-filename-template=pvr_%frame",
            trace,
        ],
    )
    paths = [folder / f"pvr_{i}.png" for i in range(n)]
    if "PVRCarbon|Finished" not in text or set(paths) != set(folder.glob("pvr_*.png")):
        raise ValueError("incomplete vendor replay")
    return {"mtk": split(raw, n), "pvr": [image(p) for p in paths]}


def check(args, source, kind, full, control):
    folder = args.output / f"{source}_{kind}"
    folder.mkdir()
    trace = folder / "output.pvrcbn"
    if kind == "convert":
        op, frames, draws = ["convert"], [0, 5], None
    elif kind == "frames":
        op, frames, draws = ["trim", "--frames", "1-3"], [1, 3], None
    else:
        op, frames, draws = ["trim", "--frame", "3", "--draws", "1-2"], [3, 3], [1, 2]
    first, last = frames
    indexes = range(first, last + 1)
    ids = [1, 2] if draws else list(range(4))
    reference = (control if draws else full)[first : last + 1]
    argv = [CLI, *op, args.inputs / SOURCES[source], "-o", trace, "--gfx-root", args.gfx_root]
    info = json.loads(run(args, folder, "export", argv))
    data = info["result"]
    if (
        info["frame_range"] != frames
        or info["draw_range"] != draws
        or info["frames"] != len(indexes)
        or info["bytes"] != trace.stat().st_size
        or data["source_frame_sha256"] != [digest(full[i]) for i in indexes]
        or data["frame_sha256"] != [digest(frame) for frame in reference]
    ):
        raise ValueError(f"{folder.name}: output range or CLI hashes disagree with independent run")
    # Check order, selected columns and animation time from the vertex push constants.
    expected = [[(20 + 40 * i, 30 + 6 * ((t + 2 * i) % 6)) for i in ids] for t in indexes]
    if submitted(args, folder, trace) != expected:
        raise ValueError(f"{folder.name}: wrong submitted scene sequence")
    # Compare the emitted UIDs against the vendor dump for this fixture.
    sidecar = trace.with_suffix(".json")
    if len(indexes) == 1:
        metadata = json.loads(sidecar.read_text())
        regions = metadata["regions"]
        calls = {}
        for line in (folder / "calls.txt").read_text().splitlines():
            uid, _, _, _, _, command = line.split(maxsplit=5)
            calls[int(uid[1:])] = command.split("(", 1)[0]
        verify_shader_roi(regions, calls)
        roi = regions["roi"]
        if (
            metadata["output"]["sha256"] != fingerprint(trace)
            or metadata["source"]["frame_index"] != first
            or regions["init"]["last_uid"] + 1 != roi["first_uid"]
            or roi["last_uid"] + 1 != regions["teardown"]["first_uid"]
            or calls[roi["first_uid"]] != "vkAcquireNextImageKHR"
            or calls[roi["last_uid"]] != "vkQueuePresentKHR"
            or regions["teardown"]["last_uid"] != max(calls)
            or regions["roi_submit_uids"] != [
                uid for uid, name in calls.items()
                if roi["first_uid"] <= uid <= roi["last_uid"] and name == "vkQueueSubmit"
            ]
        ):
            raise ValueError(f"{folder.name}: sidecar disagrees with vendor UIDs")
    elif sidecar.exists():
        raise ValueError(f"{folder.name}: unexpected single-frame sidecar")
    outputs = replay(args, folder, trace, len(indexes))
    results = []
    for j, t in enumerate(indexes):
        item = {"frame": t, "reference_sha256": digest(reference[j])}
        for player, buffers in outputs.items():
            item[f"{player}_sha256"] = digest(buffers[j])
            item[f"{player}_different_bits"] = difference(reference[j], buffers[j])["bits"]
        results.append(item)
    passed = all(not row[f"{p}_different_bits"] for p in outputs for row in results)
    print(
        folder.name, "PASS" if passed else "FAIL", "frames", len(indexes), "draws", ids, flush=True
    )
    return {
        "source": SOURCES[source],
        "operation": op,
        "output": str(trace.relative_to(args.output)),
        "bytes": trace.stat().st_size,
        "sha256": fingerprint(trace),
        "verified_draws_per_frame": ids,
        "results": results,
        "passed": passed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--timeout", type=int, default=120)
    for name, env in (("pvr", "PVR"), ("gfx-root", "GFXROOT")):
        parser.add_argument(
            "--" + name, type=Path, default=os.getenv(env), required=env not in os.environ
        )
    args = parser.parse_args()
    for name in ("output", "pvr", "gfx_root"):
        setattr(args, name, getattr(args, name).resolve())
    args.output.mkdir(parents=True)
    for key in list(os.environ):
        if key.startswith("GFXRECON_"):
            del os.environ[key]
    args.inputs = args.inputs.resolve() if args.inputs else args.output
    full, control = native(args)
    if args.inputs == args.output:
        capture(args)
    cases = [(s, k) for s in SOURCES for k in ("frames", "draws")]
    checks = [check(args, s, k, full, control) for s, k in [("gfx", "convert"), *cases]]
    passed = all(row["passed"] for row in checks)
    report = {
        "fixture": "tests/trim_scene.cpp",
        "fixture_sha256": fingerprint(SCENE),
        "format": "160x90 RGBA8 including alpha, top row first",
        "indexing": "zero-based inclusive, draws within one frame",
        "inputs_sha256": {name: fingerprint(args.inputs / name) for name in SOURCES.values()},
        "native_sha256": [digest(data) for data in full],
        "native_draws_1_2_sha256": [digest(data) for data in control],
        "frames_per_player": sum(len(row["results"]) for row in checks),
        "checks": checks,
        "passed": passed,
    }
    (args.output / "trim.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
