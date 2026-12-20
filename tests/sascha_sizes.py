#!/usr/bin/env python3
"""Compare the actual recorder outputs of a completed sascha90.sh run.

Write sascha90-sizes.csv next to sascha90.json. Deltas are MTK minus PVR,
percentages use PVR as the denominator, and uncompressed sizes include all
ZIP members as listed in the central directory. No captures are rewritten.
"""

import argparse
import csv
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from bitexact import ROOT, fingerprint
from summary90 import frames


DIRECTIONS = ("PVRCarbon_to_MTKCarbon", "MTKCarbon_to_PVRCarbon")


def index_results(results, names):
    indexed = {}
    for row in results:
        key = row["sample"], row["direction"]
        if key in indexed:
            raise ValueError(f"duplicate result for {key}")
        if row["passed"] is not True or row["different_bits"]:
            raise ValueError(f"failed comparison for {key}")
        indexed[key] = row
    if set(indexed) != {(name, direction) for name in names for direction in DIRECTIONS}:
        raise ValueError("expected both directions for each Sascha sample")
    return indexed


def measure(path, expected):
    size = path.stat().st_size
    if size != expected["trace_bytes"] or fingerprint(path) != expected["trace_sha256"]:
        raise ValueError(f"capture differs from sascha90.json: {path}")
    with ZipFile(path) as archive:
        members = archive.infolist()
    if not members or len({m.filename for m in members}) != len(members):
        raise ValueError(f"empty ZIP or duplicate members: {path}")
    return dict(
        bytes=size,
        uncompressed_bytes=sum(m.file_size for m in members),
        compressed_bytes=sum(m.compress_size for m in members),
        zip_methods="|".join(str(i) for i in sorted({m.compress_type for m in members})),
        sha256=expected["trace_sha256"],
    )


def compare(root, name, indexed):
    pvr, mtk = (indexed[name, d] for d in DIRECTIONS)
    if pvr["variant"] != mtk["variant"] or pvr["live_sha256"] != mtk["live_sha256"]:
        raise ValueError(f"{name}: different variants or source frames")
    # Follow the selected record attempt, including retries and renderheadless.
    _, _, traces = frames(root, name)
    row = dict(sample=name, variant=pvr["variant"])
    for side, path, expected in zip(("pvr", "mtk"), traces, (pvr, mtk), strict=True):
        for field, value in measure(path, expected).items():
            row[f"{side}_{field}"] = value
    delta = row["mtk_bytes"] - row["pvr_bytes"]
    row.update(
        delta_bytes=delta,
        delta_pct=round(100 * delta / row["pvr_bytes"], 6),
        delta_uncompressed_bytes=row["mtk_uncompressed_bytes"] - row["pvr_uncompressed_bytes"],
    )
    return row


def summary(rows):
    pvr = sum(r["pvr_bytes"] for r in rows)
    mtk = sum(r["mtk_bytes"] for r in rows)
    largest = max(rows, key=lambda r: abs(r["delta_bytes"]))
    relative = max(rows, key=lambda r: abs(r["delta_bytes"]) / r["pvr_bytes"])
    return dict(
        samples=len(rows),
        pvr_bytes=pvr,
        mtk_bytes=mtk,
        delta_bytes=mtk - pvr,
        delta_pct=round(100 * (mtk - pvr) / pvr, 6),
        pvr_uncompressed_bytes=sum(r["pvr_uncompressed_bytes"] for r in rows),
        mtk_uncompressed_bytes=sum(r["mtk_uncompressed_bytes"] for r in rows),
        sum_absolute_delta_bytes=sum(abs(r["delta_bytes"]) for r in rows),
        largest_absolute_delta=dict(sample=largest["sample"], delta_bytes=largest["delta_bytes"]),
        largest_relative_delta=dict(sample=relative["sample"], delta_pct=relative["delta_pct"]),
        mtk_smaller=sum(r["delta_bytes"] < 0 for r in rows),
        equal_size=sum(r["delta_bytes"] == 0 for r in rows),
        mtk_larger=sum(r["delta_bytes"] > 0 for r in rows),
        within_one_percent=sum(100 * abs(r["delta_bytes"]) <= r["pvr_bytes"] for r in rows),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    names = (ROOT / "tests/sascha90.txt").read_text().split()
    if len(names) != 90 or len(set(names)) != 90:
        parser.error("require exactly 90 distinct cases")
    try:
        results = json.loads((root / "sascha90.json").read_text())["results"]
        indexed = index_results(results, names)
        rows = [compare(root, name, indexed) for name in names]
    except (OSError, BadZipFile, KeyError, ValueError) as exc:
        parser.error(str(exc))
    with (root / "sascha90-sizes.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(summary(rows), indent=2))


if __name__ == "__main__":
    main()
