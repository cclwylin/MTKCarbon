#!/usr/bin/env python3
"""Re-open both independently recorded traces and six readbacks per case.

Refuse stale or incomplete evidence. Calculate actual differing bit counts
from the raw RGBA channels, not file encodings or perceptual similarity.
"""

import argparse
import csv
import json
from pathlib import Path
import sys

from bitexact import difference, digest, fingerprint, image, ROOT


def load(path):
    return json.loads(path.read_text())


def frames(root, name):
    if name == "renderheadless":
        work = root / name
        results = load(work / "renderheadless.json")
        if len(results) != 10 or not all(t["passed"] for t in results):
            raise ValueError("incomplete offscreen checks")
        files = [
            work / f"{key}.rgba"
            for key in ("native", "oracle", "pvr_live", "play", "mtk_live", "vendor")
        ]
        return (1024, 1024), files, (work / "reference.pvrcbn", work / "mtk.pvrcbn")

    work = root / "exact" / name
    recording = root / "recordings" / name
    control = load(recording / "reference.json")
    ref, play, record = [load(work / (stage + ".json")) for stage in ("reference", "play", "record")]
    if control["status"] != "control" or any(
        r["status"] not in ("match", "mismatch") for r in (ref, play, record)
    ):
        raise ValueError("capture or playback failed")
    if not (ref["directory"] == play["reference_directory"] == record["reference_directory"]):
        raise ValueError("different reference runs")
    baseline, reader, writer = [work / x["directory"] for x in (ref, play, record)]
    traces = (recording / "reference.pvrcbn", writer / "mtk.pvrcbn")
    if not (
        fingerprint(traces[0]) == control["trace_sha256"] == ref["trace_sha256"] == play["trace_sha256"]
        and fingerprint(traces[1]) == record["trace_sha256"]
    ):
        raise ValueError("trace mismatch")
    files = [
        baseline / "native.rgba",
        baseline / "pvr_0.png",
        recording / "live.rgba",
        reader / "out.rgba",
        writer / "live.rgba",
        writer / "pvr_0.png",
    ]
    expected = [
        ref["native_sha256"],
        ref["pvr_sha256"],
        control["live_sha256"],
        play["mtk_sha256"],
        record["live_sha256"],
        record["pvr_sha256"],
    ]
    if control["live_sha256"] != play["recorder_sha256"] or any(
        digest(image(path)) != sha for path, sha in zip(files, expected, strict=True)
    ):
        raise ValueError("readback digest mismatch")
    return (160, 90), files, traces


def results(root, name):
    (w, h), paths, traces = frames(root, name)
    frames_raw = [image(p) if w == 160 else p.read_bytes() for p in paths]
    if any(len(f) != w * h * 4 for f in frames_raw):
        raise ValueError("wrong readback size")
    native, oracle, pvr_live, mt_play, mt_live, pvr_play = frames_raw
    controls = native == oracle == pvr_live == mt_live
    rows = []
    for i, (direction, source, actual) in enumerate(
        [
            ("PVRCarbon_to_MTKCarbon", pvr_live, mt_play),
            ("MTKCarbon_to_PVRCarbon", mt_live, pvr_play),
        ]
    ):
        diff = difference(source, actual)
        variant = (
            "synchronized UBO"
            if name == "computecullandlod" and (root / "computecullandlod.patch").is_file()
            else "original"
        )
        rows.append(
            dict(
                sample=name,
                variant=variant,
                direction=direction,
                width=w,
                height=h,
                format="RGBA8",
                passed=controls and diff["bits"] == 0,
                compared_bytes=len(actual),
                different_bits=diff["bits"],
                different_bytes=diff["bytes"],
                different_pixels=diff["pixels"],
                different_alpha_bytes=diff["alpha_bytes"],
                matches_native=source == actual == native,
                matches_pvr_control=oracle == actual,
                live_sha256=digest(source),
                replay_sha256=digest(actual),
                trace_sha256=fingerprint(traces[i]),
                trace_bytes=traces[i].stat().st_size,
            )
        )
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    root = p.parse_args().root
    names = (ROOT / "tests/sascha90.txt").read_text().split()
    if len(names) != 90 or len(set(names)) != 90:
        p.error("require exactly 90 distinct cases")
    rows = []
    for name in names:
        try:
            rows.extend(results(root, name))
        except (OSError, KeyError, ValueError) as error:
            p.error(f"{name}: {error}")
    summary = dict(
        samples=len(names),
        comparisons=len(rows),
        passed=sum(r["passed"] for r in rows),
        compared_bytes=sum(r["compared_bytes"] for r in rows),
        different_bits=sum(r["different_bits"] for r in rows),
        different_pixels=sum(r["different_pixels"] for r in rows),
        different_alpha_bytes=sum(r["different_alpha_bytes"] for r in rows),
    )
    print(json.dumps(summary, indent=2))
    with (root / "sascha90.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    (root / "sascha90.json").write_text(json.dumps(dict(summary=summary, results=rows), indent=2) + "\n")
    return int(summary["passed"] != 180)


if __name__ == "__main__":
    sys.exit(main())
