#!/usr/bin/env python3
"""Compare the original >1% cases across two completed Sascha runs.

Sizes are MTK minus PVR. The raw columns partition the uncompressed bytes.
Zstd columns are isolated recompression experiments, never the measured sizes.
Only use with trusted, single-threaded Vulkan recordings from this suite.
"""

import argparse
from collections import Counter
import csv
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from sascha_sizes import DIRECTIONS, ROOT, compare, frames, index_results

sys.path.insert(0, str(ROOT))
import bundle
import capture_zip
import full_stream
import reader


def calls(path, tool):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "calls.txt"
        subprocess.run([
            tool, "--single-line", "--export-arguments=0", "--export-results=0",
            f"-o={out}", path,
        ], cwd=tmp, stdout=subprocess.DEVNULL, check=True, timeout=120)
        names = [s.split()[-1] for s in out.read_text().splitlines() if s.startswith("#")]
        if not names or names[0] != "vkCreateInstance" or names[-1] != "vkDestroyInstance":
            raise ValueError(f"incomplete Vulkan export of {path}")
        return names


def compressed(data):
    output = io.BytesIO()
    capture_zip._seekable(output, [data])
    return output.tell()


def sections(path, size):
    parts = list(bundle.read_parts(path))
    if len(parts) != 1:
        raise ValueError("expected a single calls stream")
    _, raw = parts[0]
    _, spans = reader.blocks(raw)
    code = b"".join(raw[i:j] for i, j in spans)
    layer = full_stream._manifest_end(code)
    header, device = full_stream._initialization(code)
    instance = reader.u64(header, 0)
    manifest = code.index(struct.pack("<IQ", 0x04020000, instance), layer, device)
    enum = code.index(struct.pack("<IQ", 0x04000002, instance), manifest + 28, device)
    prefix = len(raw) - len(code)
    return {
        "raw_header_blocks": prefix,
        "raw_layers": layer,
        "raw_create_instance": manifest - layer,
        "raw_physical_device": enum - manifest,
        "raw_queries_before_device": device - enum,
        "raw_from_create_device": len(code) - device,
        "raw_data_parts": size - len(raw),
        "zstd_header": compressed(raw[:spans[0][0] - 4]),
        "zstd_from_create_device": compressed(code[device:]),
    }


def analyze(old, new, name, tool):
    (base, original), (now, current) = old, new
    before = compare(base, name, original)
    after = compare(now, name, current)
    if original[name, "PVRCarbon_to_MTKCarbon"]["live_sha256"] != (
        current[name, "PVRCarbon_to_MTKCarbon"]["live_sha256"]
    ):
        raise ValueError(f"{name}: source frame changed between runs")
    old_pvr, old_mtk = frames(base, name)[2]
    pvr, mtk = frames(now, name)[2]
    vendor, local = calls(pvr, tool), calls(mtk, tool)
    expected, recorded = calls(old_pvr, tool), calls(old_mtk, tool)
    missing = Counter(expected) - Counter(recorded)
    row = dict(sample=name, old_delta_bytes=before["delta_bytes"], old_delta_pct=before["delta_pct"])
    row.update({k: after[k] for k in ("pvr_bytes", "mtk_bytes", "delta_bytes", "delta_pct")})
    row.update(old_pvr_calls=len(expected), old_mtk_calls=len(recorded),
               old_missing_queries=sum(v for k, v in missing.items() if k.startswith(("vkGet", "vkEnumerate"))),
               old_missing_debug=sum(v for k, v in missing.items() if "DebugUtils" in k),
               pvr_calls=len(vendor), mtk_calls=len(local), same_call_order=vendor == local)
    a = sections(pvr, after["pvr_uncompressed_bytes"])
    b = sections(mtk, after["mtk_uncompressed_bytes"])
    row.update({k: b[k] - a[k] for k in a})
    row["zstd_from_create_device_pct"] = round(
        100 * row["zstd_from_create_device"] / a["zstd_from_create_device"], 6
    )
    if sum(value for k, value in row.items() if k.startswith("raw_")) != after["delta_uncompressed_bytes"]:
        raise ValueError(f"{name}: incomplete raw byte breakdown")
    row["old_missing_calls"] = " ".join(f"{k}={v}" for k, v in sorted(missing.items()))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--pvr", type=Path, default=os.environ.get("PVR"))
    args = parser.parse_args()
    if not args.pvr:
        parser.error("set PVR or pass --pvr")
    tool = args.pvr.resolve() / "CLI/Linux_x86_64/PVRCarbonToTxt"
    names = (ROOT / "tests/sascha90.txt").read_text().split()

    def load(root):
        data = json.loads((root / "sascha90.json").read_text())
        return root.resolve(), index_results(data["results"], names)

    old, new = load(args.baseline), load(args.current)
    cases = []
    for name in names:
        pvr, mtk = (old[1][name, d]["trace_bytes"] for d in DIRECTIONS)
        if 100 * abs(pvr - mtk) > pvr:
            cases.append(analyze(old, new, name, tool))
    if not cases:
        parser.error("no baseline outliers")
    with (args.current / "sascha90-outliers.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(cases[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(sorted(cases, key=lambda row: -abs(row["delta_pct"])))


if __name__ == "__main__":
    main()
