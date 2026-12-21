#!/usr/bin/env python3
"""Check a trusted Helios V4 RT trim, the two ToTxt CSVs and four raw replays.

PNG previews are derived from RGB. All comparisons also include the raw
floating-point components that cannot be represented in an RGB preview.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image

from sequences import lighting_preview
from verify_snapshot_trim import csv_calls, digest, metadata, require, verify_regions


def check_uids(info, source_csv, trim_csv):
    regions = info["regions"]
    visible = verify_regions(regions, trim_csv, offscreen_rt=True)
    source = list(csv_calls(source_csv))
    waits = [(uid, f) for uid, f, name in source if name == "vkQueueWaitIdle"]
    require([f for _, f in waits] == list(range(info["source"]["frames"])), "source waits")
    frame = info["source"]["frame_index"]
    a, b = (regions["source_roi"][key] for key in ("first_uid", "last_uid"))
    start, end = (regions["frame_roi"][key] for key in ("first_uid", "last_uid"))
    if frame:
        first = waits[frame - 1][0] + 1
    else:
        launches = [uid for uid, f, name in source if f == 0 and name == "vkCmdTraceRaysKHR"]
        require(len(launches) == 1, "expected one source launch in frame zero")
        first = max((uid for uid, _, name in source
                     if uid < launches[0] and name == "vkResetCommandPool"), default=-1)
    require(first == a and waits[frame][0] == b, "source ROI differs from vendor frame boundaries")
    original = [(uid - a, name) for uid, f, name in source if a <= uid <= b and f == frame]
    selected = [(uid - start, name) for uid, f, name in csv_calls(trim_csv)
                if start <= uid <= end and f == 0]
    require(original == selected and b - a == end - start, "changed frame commands or UID offsets")
    require([n for _, n in original].count("vkCmdCopyBuffer") == 2, "expected two readback copies")
    return dict(visible_calls=visible, frame_calls=len(selected), source_waits=len(waits),
                matching_frame_commands=True)


def verify(args):
    info = metadata(args.source, args.trim)
    uids = check_uids(info, args.source_csv, args.trim_csv)
    readback = info["output"]["readback"]
    plane_size = 1920 * 1080 * 16
    require((readback["format"], readback["width"], readback["height"], readback["bytes"])
            == ("RGBA32F", 1920, 1080, 2 * plane_size), "unexpected readback layout")
    require(len(readback["planes"]) == 2, "expected two readback planes")
    args.out.mkdir(parents=True, exist_ok=False)
    outputs, inputs = {}, {}
    for label in ("pvr_source", "pvr_trim", "mtk_source", "mtk_trim"):
        path = getattr(args, label)
        require(path.is_file() and path.stat().st_size == 2 * plane_size, f"incomplete {label}")
        data = path.read_bytes()
        checksum = sha256(data).hexdigest()
        require(checksum == readback["sha256"], f"{label} and sidecar disagree")
        hashes = []
        for i, (plane, binding) in enumerate(zip(readback["planes"], (1, 5))):
            start = i * plane_size
            h = sha256(memoryview(data)[start:start + plane_size]).hexdigest()
            require((plane["binding"], plane["offset"], plane["bytes"], plane["sha256"])
                    == (binding, start, plane_size, h), f"{label} plane {i} differs from sidecar")
            hashes.append(h)
        png = args.out / f"{label}.png"
        lighting_preview(data, 1920, 1080).save(png, compress_level=4)
        with Image.open(png) as image:
            require(image.mode == "RGB" and image.size == (1920, 1080), "invalid preview")
            inputs[label] = data, image.tobytes()
        outputs[label] = dict(raw_sha256=checksum, plane_sha256=hashes, png_sha256=digest(png))

    comparisons = []
    for left, right in (("pvr_source", "mtk_trim"), ("mtk_source", "pvr_trim"),
                        ("pvr_source", "pvr_trim"), ("mtk_source", "mtk_trim")):
        a, rgb = inputs[left]
        b, other = inputs[right]
        require(a == b, f"raw bytes differ for {left} and {right}")
        require(rgb == other, f"preview pixels differ for {left} and {right}")
        comparisons.append(dict(left=left, right=right, differing_bytes=0, differing_png_pixels=0))
    result = dict(source_frame=info["source"]["frame_index"], output=info["output"]["name"],
                  uids=uids, readback_bytes=2 * plane_size, outputs=outputs, comparisons=comparisons)
    (args.out / "check.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "trim", "source-csv", "trim-csv", "pvr-source", "pvr-trim",
                 "mtk-source", "mtk-trim", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    print(json.dumps(verify(parser.parse_args())))


if __name__ == "__main__":
    main()
