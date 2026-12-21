#!/usr/bin/env python3
"""Build and verify exported MTKCarbon Sascha frames against replay and native RGBA8.

Use --captures with a sascha90.sh output directory. A repeat with the same
--scratch retries failures and reuses passes with matching input hashes.
Use a fresh scratch directory when changing the exporter or runtime.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from bitexact import ROOT, difference, digest, fingerprint


FIELDS = (
    "sample", "variant", "source", "profile", "width", "height", "format",
    "commands", "draws", "dispatches", "shaders", "readback", "verified", "matches_native", "passed",
    "compared_bytes", "different_bytes", "different_bits", "different_pixels",
    "different_alpha_bytes", "native_sha256", "replay_sha256", "cpp_sha256",
    "trace_sha256", "trace_bytes", "repeats", "check_png", "png_sha256", "error",
)


def inputs(root, name):
    base = root / name if name == "renderheadless" else root / "recordings" / name
    if name == "renderheadless":
        trace = base / "mtk.pvrcbn"
    else:
        trace = root / "exact" / name / "record" / "mtk.pvrcbn"
    return trace, base / "native.rgba"


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def compare(project, native, row):
    info = json.loads((project / "frame.json").read_text())
    for k in ("profile", "width", "height", "format", "verified", "commands",
              "draws", "dispatches", "shaders", "readback"):
        row[k] = info[k]
    if info["output"] != "frame.rgba" or info["format"] != "RGBA8":
        raise ValueError("expected RGBA8 output")
    frames = (project / "frame.rgba").read_bytes()
    n = info["bytes"]
    if len(frames) != n * row["repeats"]:
        raise ValueError("wrong repeat count")
    actual = frames[:n]
    row.update(native_sha256=digest(native), replay_sha256=info["sha256"], cpp_sha256=digest(actual))
    if not (len(native) == len(actual) == info["bytes"] == info["width"] * info["height"] * 4 > 0):
        raise ValueError("invalid frame length")
    diff = difference(native, actual)
    row.update(compared_bytes=len(actual), matches_native=native == actual,
               **{"different_" + k: v for k, v in diff.items()})
    if info["verified"] is not True or row["cpp_sha256"] != row["replay_sha256"]:
        raise ValueError("replay verification failed")
    if not row["matches_native"]:
        raise ValueError("native mismatch")
    for i in range(row["repeats"]):
        if frames[i*n:(i+1)*n] != native:
            raise ValueError(f"native mismatch at iteration {i+1}")
        if row["check_png"]:
            from PIL import Image

            path = project / f"frame_{i:04}.png"
            with Image.open(path) as png:
                if (png.size != (info["width"], info["height"]) or png.mode != "RGBA"
                        or png.tobytes() != native):
                    raise ValueError(f"PNG mismatch at iteration {i+1}")
            png_hash = fingerprint(path)
            if row.setdefault("png_sha256", png_hash) != png_hash:
                raise ValueError("PNG files differ between iterations")
    row["compared_bytes"] = len(frames)


def run_case(args, name):
    case = args.scratch / name
    case.mkdir(parents=True, exist_ok=True)
    result = case / "result.json"
    patched = name == "computecullandlod" and (args.captures / "computecullandlod.patch").is_file()
    row = dict(sample=name, variant="synchronized UBO" if patched else "original", source="mtk",
               repeats=args.repeat, check_png=args.check_png)
    attempt = None
    stage = "input"
    try:
        trace, baseline = inputs(args.captures, name)
        native = baseline.read_bytes()
        row.update(trace_sha256=fingerprint(trace), trace_bytes=trace.stat().st_size,
                   native_sha256=digest(native))
        if result.is_file():
            old = json.loads(result.read_text())
            if old.get("passed") is True and all(old.get(k) == v for k, v in row.items()):
                return old, "resumed"
        attempt = Path(tempfile.mkdtemp(prefix="run-", dir=case))
        project = attempt / "project"
        stage = "export-cpp"
        with (attempt / "stderr.log").open("wb") as err, (attempt / "stdout.log").open("wb") as out:
            subprocess.run([ROOT / "MTKCarbon", "export-cpp", trace, "-o", project, "--verify",
                            "--repeat", str(args.repeat)],
                           cwd=attempt, stdin=subprocess.DEVNULL, stdout=out, stderr=err, check=True)
        stage = "comparison"
        compare(project, native, row)
        shutil.rmtree(project)
        row.update(passed=True, error="")
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        if attempt is None:
            attempt = Path(tempfile.mkdtemp(prefix="run-", dir=case))
        with (attempt / "stderr.log").open("a") as err:
            print(f"{stage}: {exc}", file=err)
        row.update(passed=False, error=stage)
    write_json(attempt / "result.json", row)
    write_json(result, row)
    return row, "passed" if row["passed"] else "FAILED"


def main():
    names = (ROOT / "tests/sascha90.txt").read_text().split()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="results CSV")
    parser.add_argument("--samples", choices=names, nargs="+", default=names)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--repeat", type=int, default=1, help="run the same ROI N times")
    parser.add_argument("--check-png", action="store_true", help="also decode PNGs with Pillow")
    args = parser.parse_args()
    if not 1 <= args.repeat <= 1000:
        parser.error("repeat must be between 1 and 1000")
    if len(set(names)) != 90 or len(names) != 90 or args.jobs < 1:
        parser.error("expected 90 distinct cases and a positive worker count")
    args.captures = args.captures.resolve()
    args.scratch = args.scratch.resolve()
    if not args.captures.is_dir():
        parser.error("missing captures directory")
    cases = [n for n in names if n in args.samples]
    results = {}
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {pool.submit(run_case, args, case): case for case in cases}
        for future in as_completed(pending):
            key = pending[future]
            results[key], status = future.result()
            print(f"[{len(results)}/{len(cases)}]", key, status, flush=True)
    rows = [results[key] for key in cases]
    summary = dict(samples=len(set(args.samples)), comparisons=len(rows),
                   passed=sum(r["passed"] for r in rows), failed=sum(not r["passed"] for r in rows))
    for field in ("compared_bytes", "different_bytes", "different_bits", "different_pixels", "different_alpha_bytes"):
        summary[field] = sum(r.get(field, 0) for r in rows)
    write_json(args.scratch / "summary.json", dict(summary=summary, results=rows))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(summary, indent=2))
    return int(bool(summary["failed"]))


if __name__ == "__main__":
    sys.exit(main())
