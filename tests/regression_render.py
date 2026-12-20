#!/usr/bin/env python3
"""Check the independent renderheadless recorder and player on Mesa lavapipe.

Run after make with the pinned Sascha build and the 2026 R2 vendor tools.
Example: python3 tests/regression_render.py /path/to/bin new-results --pvr /opt/PVRCarbon
Supply --reference to reuse an existing original 1024x1024 capture and
skip the live source readback during PVRCarbon recording.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import zipfile

from sascha_suite import ROOT, app, invoke

sys.path.insert(0, str(ROOT))
import bundle

CLI = ROOT / "MTKCarbon"
SIZE = 1024 * 1024 * 4
BACKGROUND = bytes((0, 0, 51, 255))


def alpha_control(source, output):
    """Change exactly one clear alpha in a private copy of the pinned capture."""
    [(member, data)] = bundle.read_parts(source)
    # vkCmdBeginRenderPass, 2 clear values, followed by RGBA and depth/stencil.
    key = struct.pack("<Q4f", 2, 0.0, 0.0, 0.2, 1.0)
    pos = data.find(key)
    if (data.count(key) != 1 or pos < 76 or
            struct.unpack_from("<I", data, pos - 76)[0] != 0x04000085 or
            struct.unpack_from("<III", data, pos - 20) != (1024, 1024, 2)):
        raise ValueError("expected one renderheadless pass with the default clear color")
    changed = bytearray(data)
    struct.pack_into("<f", changed, pos + 20, 0.25)
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED) as trace:
        trace.writestr(member, changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin", type=Path, help="directory containing renderheadless")
    parser.add_argument("output", type=Path, help="new result directory")
    parser.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    os.environ.pop("MTK_RENDER_DROP_DRAW", None)
    args.bin = args.bin.resolve()
    args.pvr = args.pvr.resolve()
    work = args.output.resolve()
    work.mkdir(parents=True)
    layer = ROOT / "tests/headless_observer"
    if not (layer / "libRenderCheck.so").is_file():
        raise ValueError("missing renderheadless observer, run make first")
    observer = dict(VK_LAYER_PATH=layer, VK_INSTANCE_LAYERS="VK_LAYER_MTK_render_check")
    program = app(args, "renderheadless")
    player = args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer"
    rows = []

    def pixels(path):
        raw = path.read_bytes()
        if len(raw) != SIZE:
            raise ValueError(f"{path} has {len(raw)} bytes, expected {SIZE}")
        return raw

    def compare(label, actual, expected):
        differences = sum(a != b for a, b in zip(actual, expected, strict=True))
        alpha = sum(a != b for a, b in zip(actual[3::4], expected[3::4], strict=True))
        rows.append(dict(
            test=label, mode="standalone", passed=differences == 0, bytes=len(actual),
            different_bytes=differences, different_alpha_bytes=alpha,
            expected_sha256=hashlib.sha256(expected).hexdigest(),
            actual_sha256=hashlib.sha256(actual).hexdigest(),
        ))
        print(label, differences, "different bytes including", alpha, "alpha differences")

    def vendor(trace, label):
        target = work / (label + ".rgba")
        text = invoke(work, label, [player, "--offscreen", trace], **observer, MTK_RENDER_RAW=target)
        if "File loading has finished (0 errors" not in text or "PVRCarbon|Finished" not in text:
            raise ValueError(f"{label} failed to confirm playback")
        return pixels(target)

    def replay(trace, label):
        target = work / (label + ".rgba")
        invoke(work, label, [CLI, "play", trace, "--profile", "renderheadless", "-o", target])
        return pixels(target)

    live = work / "native.rgba"
    invoke(work, "native", program, **observer, MTK_RENDER_RAW=live)
    baseline = pixels(live)
    if baseline[:4] != BACKGROUND or baseline == BACKGROUND * (SIZE // 4):
        raise ValueError("missing renderheadless geometry or unexpected clear color")
    if args.reference:
        reference = args.reference.resolve()
        pvr_source = baseline
    else:
        reference = work / "reference.pvrcbn"
        # Place the observer closest to the driver so it sees the pixels the
        # application actually reads while recording, after recorder changes.
        pvr_live = work / "pvr_live.rgba"
        invoke(work, "capture", program,
               VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon:VK_LAYER_MTK_render_check",
               VK_LAYER_PATH=f"{args.pvr}/Recorder/Vk/Linux_x86_64:{layer}",
               MTK_RENDER_RAW=pvr_live, PVRCARBON_filename=reference,
               PVRCARBON_frame_grab_enable="false", PVRCARBON_memory_tracking_mode="compare")
        pvr_source = pixels(pvr_live)
        compare("PVRCarbon_live", pvr_source, baseline)

    compare("PVRCarbon_to_PVRCarbon", vendor(reference, "oracle"), pvr_source)
    compare("PVRCarbon_to_MTKCarbon", replay(reference, "play"), pvr_source)

    # Only the recorder receives the drop switch. Both players must obtain
    # the changed index counts from the new trace.
    for suffix, env, expected in (
        ("", {}, baseline),
        ("_no_draw", {"MTK_RENDER_DROP_DRAW": 1}, BACKGROUND * (SIZE // 4)),
    ):
        independent = work / ("mtk" + suffix + ".pvrcbn")
        mtk_live = work / ("mtk_live" + suffix + ".rgba")
        invoke(work, "record" + suffix, [
            CLI, "record", "--profile", "renderheadless", "--rgba", mtk_live,
            "-o", independent, "--", *program
        ], **env)
        source = pixels(mtk_live)
        compare("MTKCarbon_live" + suffix, source, expected)
        compare("MTKCarbon_to_PVRCarbon" + suffix, vendor(independent, "vendor" + suffix), source)
        compare("MTKCarbon_to_MTKCarbon" + suffix, replay(independent, "roundtrip" + suffix), source)

        # Auto must choose the offscreen profile even though the full recorder
        # emitted a loader manifest instead of the old normalized draw stream.
        auto = work / ("auto" + suffix + ".rgba")
        invoke(work, "auto" + suffix, [CLI, "play", independent, "-o", auto])
        if pixels(auto) != source:
            raise ValueError("automatic renderheadless replay mismatch")

    # RGB-only output with alpha filled as 255 could pass the opaque sample.
    # This control keeps the triangles opaque and changes the background alpha.
    modified = work / "alpha.pvrcbn"
    alpha_control(reference, modified)
    oracle = vendor(modified, "alpha_vendor")
    if (set(oracle[3::4]) != {64, 255} or
            any(oracle[i::4] != baseline[i::4] for i in range(3))):
        raise ValueError("alpha control did not preserve RGB and change background alpha")
    compare("PVRCarbon_to_MTKCarbon_alpha", replay(modified, "alpha_play"), oracle)
    (work / "renderheadless.json").write_text(json.dumps(rows, indent=2) + "\n")
    return int(not all(row["passed"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
