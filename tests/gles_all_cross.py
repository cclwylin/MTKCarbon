#!/usr/bin/env python3
"""Cross-check only the native Pass stream written by tests/gles_all.py.

Run with SUITE PVR NATIVE_DIR OUTPUT_DIR. Use --follow to keep taking new
Pass cases while native screening is in progress. Restart with the same
arguments to resume. Each batches/*.json.gz is an atomic JSON array of
per-name results, including captured sizes, readback hashes, failures and
tool build. summary.json is derived from those arrays and can be rebuilt
with --report. Only full byte comparisons from cross() count as matches.
Use --retry-only to recheck unresolved cases without advancing the queue.
Each affected batch is archived under retries/ before an atomic replacement.
"""

import argparse
import fcntl
import gzip
import hashlib
import json
import os
import re
import signal
import time
from collections import Counter, defaultdict
from pathlib import Path

from gles_all import COMPUTE, eligible, subsets, write_json
from regression_pause import gles_issue, paused, request_pause
from gles_coverage import (
    BUFFER_READ_PREFIX,
    BUFFER_READ_WRITE_PREFIX,
    BUFFER_WRITE_READ_PREFIX,
    DISPLAY,
    ROOT,
    VERSIONS,
    buffer_map_reads,
    buffer_map_sequence,
    buffer_read_map,
    classify,
    cross,
    digest,
    disk_use,
    library,
    roster,
)

BATCH = 64
DIRECTIONS = ("pvr_to_mtk", "mtk_to_pvr")
# These driver tests adapt the draw count to elapsed time. Their verdict
# measures glFlush/glFinish latency, not the values of the 1x1 fence reads.
DRIVER_TIMING = frozenset(
    f"dEQP-GLES{version}.functional.flush_finish.{case}"
    for version in ("2", "3")
    for case in ("wait", "flush", "finish", "flush_wait", "finish_wait")
)
BUILD_FILES = (
    "MTKCarbon",
    "gles_play.py",
    "full_stream.py",
    "reader.py",
    "gles_record.py",
    "gles_state.py",
    "gles_state_blocks.py",
    "native/libgles.so",
    "tests/gles_coverage.py",
    "tests/ssbo.c",
    "tests/gles_draw_buffers.c",
    "tests/gles_feedback_arrays.c",
    "tests/gles_unused_indices.c",
    "tests/gles_flush_probe.py",
    "tests/gles_all_cross.py",
    "tests/regression_pause.py",
)


def read_json(path):
    return json.loads(path.read_text())


def native_snapshot(source, catalog):
    # Native appends one complete gzip member before atomically publishing
    # summary.json. Read only the published lines, even if another is in flight.
    totals = read_json(source / "summary.json")["total"]
    n = totals["statuses"].get("Pass", 0)
    with gzip.open(source / "pass.txt.gz", "rt") as stream:
        names = [stream.readline().rstrip("\n") for _ in range(n)]
    if len(set(names)) != n or not catalog.issuperset(names):
        raise ValueError("duplicate, truncated or ineligible native Pass entry")
    return names, totals


def evaluate(args, name, build):
    if name in DRIVER_TIMING:
        return dict(
            name=name, build=build, cross="DriverTiming", reference="ExcludedDriver",
            observed="Skipped", pvr_record="Skipped", mtk_record="Skipped",
            pvr_to_mtk_result="Skipped", mtk_to_pvr_result="Skipped",
            pvr_to_mtk="NotRun", mtk_to_pvr="NotRun",
        )
    start = time.monotonic()
    row = cross(args, name)
    row.update(build=build, seconds=round(time.monotonic() - start, 3))
    if row["observed"] != "Pass":
        ref = "ObservationFailed"
    elif not row.get("reference_sha256"):
        ref = "NoReadback"
    elif not row.get("images") and not row.get("reads"):
        ref = "UnverifiedReadback"
    else:
        ref = "Comparable"
    row["reference"] = ref
    for direction in DIRECTIONS:
        row[direction + "_result"] = classify(row, direction)
        if row[direction] == "Match" and ref != "Comparable":
            raise RuntimeError("missing comparison basis for " + name)
    return row


# This old checkpoint predates typed GL_TEXTURE_BUFFER observations. Its
# missing layout can be recovered from the original 64 RGBA32F texels.
TEXTURE_STORE = "dEQP-GLES31.functional.image_load_store.buffer.store.rgba32f"


def verified_map_retry(before, after):
    """Recover a missing read layout only from the original bytes and both map traces."""
    name = before["name"]
    ref = before.get("reference_sha256")
    if (not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{64}", ref)
            or before.get("images") != 0 or "native_maps" in before or "reads" in before):
        return False
    # The checkpoint and the new evaluation have both been JSON-serialized.
    if name == TEXTURE_STORE:
        if (before.get("mtk_live_sha256") != ref or before.get("mtk_record") != "Pass"
                or "mtk_play_sha256" in before or "pvr_play_sha256" in before):
            return False
        maps = [["8c2a", "0", "1024", "1"]]
        reads = [["8c2a", 1024]]
        reason = "invalid texture buffer mapping"
    else:
        if not buffer_read_map(name):
            return False
        maps = [list(entry) for entry in buffer_map_sequence(name)]
        reads = [list(entry) for entry in buffer_map_reads(name)]
        reason = "unsupported storage map" if name.startswith(BUFFER_READ_WRITE_PREFIX) else None
    # A rejected map stops playback before the readback can be published.
    # Accept missing bytes only for that precise error and a stable source.
    if before.get("mtk_play_sha256") != ref and not (
            reason and "mtk_play_sha256" not in before
            and before.get("observed") == before.get("pvr_record") == "Pass"
            and before.get("pvr_to_mtk_result") == "RejectedReplayCall"
            and re.fullmatch(r"MTKCarbon: GLES offset 0x[0-9a-f]+, opcode 0x20000cf: " + reason,
                             before.get("mtk_play_reason", ""))):
        return False
    return (
        after.get("cross") == "Both" and after.get("reference") == "Comparable"
        and all(after.get(k) == "Pass" for k in ("observed", "typed_observer", "pvr_record", "mtk_record"))
        and all(after.get(k) == "Match" for k in
                ("live", "mtk_to_pvr", "pvr_to_mtk", "pvr_to_mtk_result", "mtk_to_pvr_result"))
        and all(after.get(k) == ref for k in
                ("reference_sha256", "typed_sha256", "mtk_live_sha256", "mtk_play_sha256", "pvr_play_sha256"))
        and after.get("native_maps") == after.get("pvr_play_maps") == maps
        and after.get("reads") == after.get("pvr_play_reads") == reads
    )


def retry_batch(path, history, run, stopping):
    """Publish only confirmed repairs. Never lose a previous reference."""
    original = path.read_bytes()
    batch = json.loads(gzip.decompress(original))
    changed = False
    for i, before in enumerate(batch):
        if stopping():
            break
        if not gles_issue(before):
            continue
        name = before["name"]
        if not changed:
            history.mkdir(parents=True, exist_ok=True)
            (history / path.name).write_bytes(original)
            changed = True
        # evaluate() returns tuples for the read rectangles and typed shapes.
        # Compare them in the same JSON representation as the checkpoint.
        after = json.loads(json.dumps(run(name)))
        if after["name"] != name:
            raise ValueError("unexpected retry result")
        write_json(history / f"{path.stem}-{i}.json", after)
        same_ref = not before.get("reference_sha256") or all(
            before.get(k) == after.get(k)
            for k in ("reference_sha256", "images", "rectangles",
                      "typed_rectangles", "read_format")
        )
        if (before.get("reference") == "UnverifiedReadback"
                and (name == TEXTURE_STORE or name.startswith((
                    BUFFER_READ_PREFIX + "map_write.", BUFFER_WRITE_READ_PREFIX, BUFFER_READ_WRITE_PREFIX)))):
            same_ref &= verified_map_retry(before, after)
        elif before.get("reference_sha256"):
            same_ref &= before.get("reads") == after.get("reads")
        if before.get("observed_tf_sha256"):
            same_ref &= before["observed_tf_sha256"] == after.get("observed_tf_sha256")
        for metadata in ("reference_surfaces", "native_maps"):
            if before.get(metadata):
                same_ref &= before[metadata] == after.get(metadata)
        if gles_issue(after) or not same_ref or after["cross"] == "DriverTiming":
            print("Unresolved", name, after["cross"], "reference stable", same_ref, flush=True)
            continue
        batch[i] = after
        print("Rechecked", name, after["cross"], flush=True)
    if changed:
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps(batch, separators=(",", ":")).encode(), 2))
        tmp.replace(path)
    return changed


class Journal:
    def __init__(self, work):
        self.work = work
        self.batchdir = work / "batches"
        self.batchdir.mkdir(exist_ok=True)
        self.files = 0
        self.partial = []
        self.seen = set()
        self.driver_timing = set()
        self.tallies = defaultdict(lambda: defaultdict(Counter))
        for path in sorted(self.batchdir.glob("*.json.gz")):
            self.files += 1
            if path != self.path or self.partial:
                raise ValueError("missing or incomplete earlier batch")
            with gzip.open(path, "rt") as file:
                batch = json.load(file)
            if not 1 <= len(batch) <= BATCH:
                raise ValueError("invalid checkpoint length")
            for row in batch:
                self.count(row)
            if len(batch) < BATCH:
                self.partial = batch

    @property
    def path(self):
        return self.batchdir / f"{self.files:08}.json.gz"

    def count(self, row):
        name = row["name"]
        if name in self.seen:
            raise ValueError("duplicate cross result " + name)
        if row["cross"] == "DriverTiming":
            if name not in DRIVER_TIMING or row["reference"] != "ExcludedDriver":
                raise ValueError("unexpected driver timing exclusion " + name)
            self.driver_timing.add(name)
        self.seen.add(name)
        for key in subsets(name):
            counts = self.tallies[key]
            for field in (
                "reference",
                "cross",
                "observed",
                "pvr_record",
                "mtk_record",
                "pvr_to_mtk_result",
                "mtk_to_pvr_result",
                "build",
            ):
                counts[field][row[field]] += 1

    def save(self, row):
        if not self.partial:
            self.files += 1
        self.partial.append(row)
        tmp = self.path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", compresslevel=2) as out:
            json.dump(self.partial, out, separators=(",", ":"))
        tmp.replace(self.path)
        self.count(row)
        if len(self.partial) == BATCH:
            self.partial = []

    def progress(self, state, total, passes, current=None):
        attempted = len(self.seen)
        info = {
            "updated_utc": time.strftime("%FT%TZ", time.gmtime()),
            "state": state,
            "current": current,
            "native_snapshot": total,
            "native_pass": passes,
            "attempted": attempted,
            "pending": passes - attempted,
            "driver_timing": sorted(self.driver_timing),
            "results": self.tallies,
        }
        write_json(self.work / "summary.json", info)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("suite", "pvr", "native", "work"):
        parser.add_argument(key, type=lambda p: Path(p).resolve())
    parser.add_argument("--timeout", type=float, default=45, help="per process seconds")
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--stop-after", type=int, help="total checkpointed cases")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--retry-only", action="store_true")
    args = parser.parse_args()
    if args.retry_only and (args.report or args.follow or args.stop_after):
        parser.error("--retry-only cannot be combined with --report, --follow or --stop-after")
    if args.timeout <= 0 or (args.stop_after is not None and args.stop_after < 1):
        parser.error("timeout and stop-after must be positive")
    args.work.mkdir(parents=True, exist_ok=True)
    lock = (args.work / "worker.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.nice(max(0, 15 - os.nice(0)))
    groups, _ = eligible(roster(args.suite))
    names = [n for ns in groups.values() for n in ns]
    catalog = set(names)
    manifest = read_json(args.native / "manifest.json")
    if (
        manifest["display"] != DISPLAY
        or manifest["names_sha256"]
        != hashlib.sha256("\n".join(names).encode()).hexdigest()
        or manifest["binaries"]
        != {v: digest(args.suite / f"gles{v}" / f"deqp-gles{v}") for v in VERSIONS}
    ):
        parser.error("native suite or catalog changed")
    path = args.work / "manifest.json"
    if path.exists() and read_json(path) != manifest:
        parser.error("native input changed, choose a separate output directory")
    write_json(path, manifest)
    job = Journal(args.work)
    if not args.report:
        args.egl = library("libEGL.so.1", "eglGetDisplay")
        args.gles = library("libGLESv2.so.2", "glReadPixels")
        vendor = {
            "player": args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
            "recorder": args.pvr / "Recorder/GLES/Linux_x86_64/libPVRCarbon.so",
        }
        build_data = {k: digest(p) for k, p in vendor.items()}
        build_data.update(
            egl=digest(Path(args.egl)),
            gles=digest(Path(args.gles)),
            timeout=args.timeout,
        )
    # Let the current case finish and clean up subprocesses before stopping.
    stop = False

    def request_stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    stamp = None
    if args.retry_only:
        passes, total = native_snapshot(args.native, catalog)
        if not job.seen.issubset(passes):
            parser.error("previous cross result no longer in native Pass stream")
        build_data.update({f: digest(ROOT / f) for f in BUILD_FILES})
        build = hashlib.sha256(json.dumps(build_data, sort_keys=True).encode()).hexdigest()[:16]
        write_json(args.work / f"build-{build}.json", build_data)
        history = args.work / "retries" / str(time.time_ns())

        def run(name):
            job.progress("Rechecking", total, len(passes), name)
            row = evaluate(args, name, build)
            if any(digest(ROOT / f) != build_data[f] for f in BUILD_FILES):
                raise ValueError("GLES build changed during retry")
            return row

        for path in sorted(job.batchdir.glob("*.json.gz")):
            if stop:
                break
            if retry_batch(path, history, run, lambda: stop):
                job = Journal(args.work)
        job.progress("Paused" if len(job.seen) < len(passes) or total["pending"] else "Complete",
                     total, len(passes))
        return
    while True:
        if paused():
            stop = True
        passes, total = native_snapshot(args.native, catalog)
        if not job.seen.issubset(passes):
            parser.error("previous cross result no longer in native Pass stream")
        pending = [n for n in passes if n not in job.seen]
        pending.sort(key=lambda n: not n.startswith(COMPUTE + "."))
        if (
            args.report
            or stop
            or not pending
            or (args.stop_after and len(job.seen) >= args.stop_after)
        ):
            waiting = (
                args.follow
                and not pending
                and total["pending"]
                and not stop
                and not args.report
            )
            state = (
                "Waiting"
                if waiting
                else "Complete"
                if not pending and not total["pending"]
                else "Paused"
            )
            job.progress(state, total, len(passes))
            if not waiting:
                break
            time.sleep(10)
            continue
        if disk_use(args.work) > 144 * 1024**2:
            raise RuntimeError("journal storage limit reached")
        for name in pending[:32]:
            if stop or paused() or (args.stop_after and len(job.seen) >= args.stop_after):
                break
            version = tuple((ROOT / f).stat().st_mtime_ns for f in BUILD_FILES)
            if version != stamp:
                build_data.update({f: digest(ROOT / f) for f in BUILD_FILES})
                build = hashlib.sha256(
                    json.dumps(build_data, sort_keys=True).encode()
                ).hexdigest()[:16]
                write_json(args.work / f"build-{build}.json", build_data)
                stamp = version
            job.progress("Running", total, len(passes), name)
            row = evaluate(args, name, build)
            if version != tuple((ROOT / f).stat().st_mtime_ns for f in BUILD_FILES):
                # Never attribute a mixed-version run to either build.
                break
            job.save(row)
            if gles_issue(row):
                request_pause(name, row["cross"])
            if len(job.seen) % 100 == 0:
                print(len(job.seen), job.tallies["total"]["cross"], flush=True)
    print((args.work / "summary.json").read_text())


if __name__ == "__main__":
    main()
