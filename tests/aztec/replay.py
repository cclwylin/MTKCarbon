#!/usr/bin/env python3
"""Replay the two published Aztec captures with no GFXBench installation."""

import argparse
import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from run import ROOT, config, digest, execute, fingerprint, stream


def verify(key, folder, reference):
    outputs = stream(folder, key, config.WARMUP + 60)[config.WARMUP :]
    for i, (data, expected) in enumerate(zip(outputs, reference, strict=True)):
        if digest(data) != expected:
            raise ValueError(f"{key}: SHA-256 differs at scene time {i} s")
    print(key, "60/60 exact against native SHA-256", flush=True)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path, help="directory containing pvr.pvrcbn and mtk.pvrcbn")
    parser.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    parser.add_argument("--timeout", type=int, default=1800)
    args = parser.parse_args()
    args.pvr = args.pvr.resolve()
    args.frames = 60
    report = json.loads((ROOT / "reports/aztec60.json").read_text())
    with (ROOT / "reports/aztec60.csv").open() as f:
        rows = list(csv.DictReader(f))
    expected = [row["native_sha256"] for row in rows]
    if [int(row["time_ms"]) for row in rows] != list(range(0, 60000, 1000)) or len(set(expected)) != 60:
        raise ValueError("invalid native reference")
    with TemporaryDirectory() as tmp:
        args.output = Path(tmp)
        for key in ("mtk", "pvr"):
            path = (args.captures / (key + ".pvrcbn")).resolve()
            if fingerprint(path) != report["traces"][key]["sha256"]:
                raise ValueError(f"wrong capture: {path}")
            (args.output / path.name).symlink_to(path)
        runs = []
        for target in ("mtk_play", "pvr_play"):
            execute(args, target)
            runs.append(verify(target, args.output, expected))
        if runs[0] != runs[1]:
            raise ValueError("replay pixels differ")


if __name__ == "__main__":
    main()
