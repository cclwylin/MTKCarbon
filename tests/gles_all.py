#!/usr/bin/env python3
"""Screen eligible native dEQP GLES cases in one resumable low-priority worker.

Each atomic batches/*.json.gz file records a submitted list, its QPA results
and the process status. results.csv.gz and pass.txt.gz are rebuilt at startup
from those files. Restart with the same arguments after any interruption.
"""
import argparse
from collections import Counter
import csv
import fcntl
import gzip
import hashlib
from html import unescape
import json
import os
from pathlib import Path
import signal
import tempfile
import time

from gles_coverage import (
    ASTC_CUBE_DISPLAY, COPY_DISPLAY, DISPLAY, ROOT, VERSIONS, case_display, command,
    digest, environment, roster, setup_job,
)
from gles_screen import FLAGS, REV, parse
from regression_pause import paused

COMPUTE = "dEQP-GLES31.functional.compute"
COLUMNS = ("name", "native", "qpa", "reason", "batch", "batch_exit", "attempt")
EXCLUDE = ("info", "capability", "stress", "performance")


def exclusion(name):
    parts = name.split(".")
    if parts[1] in EXCLUDE:
        return parts[1]
    if "negative_api" in parts:
        return "negative_api"
    for prefix in ("driver", "stress"):
        if any(part.startswith(prefix) for part in parts[1:]):
            return prefix + "*"
    return None


def eligible(groups):
    kept, skipped = {}, {}
    for group, cases in groups.items():
        for name in cases:
            reason = exclusion(name)
            if reason:
                skipped[name] = reason
            else:
                kept.setdefault(group, []).append(name)
    return kept, skipped


def scheduled(groups, size):
    # Finish the compute subgroup first, then rotate through groups.
    compute = groups.get(COMPUTE, [])
    for i in range(0, len(compute), size):
        yield compute[i:i + size]
    others = [ns for key, ns in groups.items() if key != COMPUTE]
    for i in range(0, max(map(len, others), default=0), size):
        for names in others:
            if i < len(names):
                yield names[i:i + size]


def probe(args, names, retry):
    from case_time import apply_case_limit, run_timed

    display = case_display(names[0])
    if any(case_display(name) != display for name in names):
        raise ValueError("mixed GLES surface sizes in a batch")
    env = environment()
    env.update(MESA_SHADER_CACHE_DIR=str(args.out / "mesa"), MESA_SHADER_CACHE_MAX_SIZE="32M")
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        work = Path(tmp)
        setup_job(args.suite, work)
        (work / "run.list").write_text("\n".join(names) + "\n")
        cmd = ["prlimit", "--as=1610612736", "--fsize=33554432", "--core=0", "--",
               command(args.suite, names[0])[0], *FLAGS, *display]
        start = time.monotonic()
        cause, expired_name = run_timed(cmd, work, env, args.timeout, names)
        elapsed = round(time.monotonic() - start, 3)
        log = work / "run.qpa"
        found = parse(log, set(names), cause)
        if not found:
            raise RuntimeError(f"no QPA start for {names[0]} ({cause or 'empty log'}), "
                               "check the Mesa environment before resuming")
        if not cause and len(found) != len(names):
            raise RuntimeError(f"unexpected missing cases after a normal exit for {names[0]}")
        # Only a watchdog signal from an individual Mesa draw can exclude
        # the active test. Keep the actual QPA verdict in the separate column.
        raw = {name: status for name, (status, _) in found.items()}
        if expired_name is not None:
            apply_case_limit(found, log, expired_name)
        abnormal = cause if expired_name is None else ""
        rows = []
        for name in names:
            status, detail = found.get(name, ("NotReached", cause))
            if status == "Pass" and abnormal:
                status = "PassAbnormalExit"
            rows.append((name, status, raw.get(name, "NotReached"), unescape(detail) or abnormal))
    batch = dict(seconds=elapsed, retry=retry, exit=cause or "exit 0", rows=rows)
    if display != DISPLAY:
        batch["display"] = display
    return batch


def subsets(name):
    yield "total"
    yield name.split(".")[0]
    if name.startswith(COMPUTE + "."):
        yield "compute"


def write_json(path, info):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(info, indent=2) + "\n")
    tmp.replace(path)


class Journal:
    def __init__(self, args, groups, excluded):
        self.excluded = Counter(excluded.values())
        self.args = args
        self.work = args.out
        self.catalog = {n for names in groups.values() for n in names}
        self.totals = Counter(k for n in self.catalog for k in subsets(n))
        self.counts = {k: Counter() for k in self.totals}
        self.seen = set()
        self.retry = set()
        self.attempts = Counter()
        self.batches = 0
        self.seconds = 0.0
        self.exits = Counter()
        self.summary = self.work / "summary.json"
        self.batch_dir = self.work / "batches"
        self.batch_dir.mkdir(exist_ok=True)
        self.passes = self.work / "pass.txt.gz"
        self.results = self.work / "results.csv.gz"
        self.rebuild()
        self.progress()

    def rebuild(self):
        # A killed writer may have left a partial gzip member. Batch files
        # are authoritative, so never append to an unverified export.
        passes = self.passes.with_suffix(".tmp")
        results = self.results.with_suffix(".tmp")
        with gzip.open(passes, "wt", compresslevel=1) as names, \
                gzip.open(results, "wt", compresslevel=1, newline="") as records:
            writer = csv.writer(records)
            writer.writerow(COLUMNS)
            for i, path in enumerate(sorted(self.batch_dir.glob("*.json.gz")), 1):
                if path.name != f"{i:08}.json.gz":
                    raise ValueError(f"missing batch {i}")
                with gzip.open(path, "rt") as f:
                    self.update(json.load(f), names, writer)
        passes.replace(self.passes)
        results.replace(self.results)

    def update(self, batch, passes, writer):
        self.batches += 1
        self.seconds += batch["seconds"]
        self.exits[batch["exit"]] += 1
        for name, status, qpa, detail in batch["rows"]:
            if name not in self.catalog or name in self.seen:
                raise ValueError("unknown or duplicate result " + name)
            if status == "NotReached":
                continue
            if batch["retry"] != (name in self.retry):
                raise ValueError("unexpected retry " + name)
            self.attempts[name] += 1
            # Old copy probes could stall on a short pbuffer or raise
            # SIGFPE verifying an oversized ASTC cube. Keep both original
            # attempts, then retry once with the corrected surface.
            if status == "Interrupted":
                old_timeout = (batch["exit"] == "timeout" and "display" not in batch
                               and case_display(name) != DISPLAY)
                old_cube = (batch["exit"] == "exit -8" and batch.get("display") == COPY_DISPLAY
                            and case_display(name) == ASTC_CUBE_DISPLAY)
                if old_timeout or old_cube:
                    self.retry.add(name)
                    continue
            # A batch can exhaust its address space or hit the deadline.
            # Retry once in a fresh process under the same limits. Keep a
            # repeated failure visible and never retry a confirmed slow draw.
            if status in ("Interrupted", "PassAbnormalExit", "ResourceError") and not batch["retry"]:
                self.retry.add(name)
                continue
            self.retry.discard(name)
            self.seen.add(name)
            writer.writerow((name, status, qpa, detail, self.batches,
                             batch["exit"], self.attempts[name]))
            if status == "Pass":
                passes.write(name + "\n")
            for key in subsets(name):
                self.counts[key][status] += 1

    def append(self, batch):
        path = self.batch_dir / f"{self.batches+1:08}.json.gz"
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", compresslevel=1) as f:
            json.dump(batch, f)
        tmp.replace(path)
        with gzip.open(self.passes, "at", compresslevel=1) as names, \
                gzip.open(self.results, "at", compresslevel=1, newline="") as records:
            self.update(batch, names, csv.writer(records))
        self.progress()

    def progress(self):
        states = {}
        for key, total in sorted(self.totals.items()):
            counts = self.counts[key]
            done = sum(counts.values())
            states[key] = dict(catalog=total, resolved=done, pending=total - done,
                               complete_qpa=done - counts["Interrupted"] - counts["SlowTimeout"],
                               statuses=counts)
        write_json(self.summary, dict(installed=len(self.catalog) + sum(self.excluded.values()),
                                     excluded=self.excluded, eligible=len(self.catalog),
                                     updated_utc=time.strftime("%FT%TZ", time.gmtime()),
                                     batches=self.batches, exits=self.exits,
                                     elapsed_seconds=round(self.seconds, 2),
                                     awaiting_retry=len(self.retry), **states))

    def run(self, groups):
        for names in scheduled(groups, self.args.batch):
            while True:
                if self.args.stop_after and self.batches >= self.args.stop_after:
                    return
                pending = [n for n in names if n not in self.seen]
                if not pending:
                    break
                if paused():
                    return
                retry = [n for n in pending if n in self.retry]
                if retry:
                    self.append(probe(self.args, retry[:1], True))
                else:
                    display = case_display(pending[0])
                    batch = [n for n in pending if case_display(n) == display]
                    self.append(probe(self.args, batch, False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--stop-after", type=int, metavar="BATCHES")
    parser.add_argument("--report", action="store_true", help="rebuild exports only")
    args = parser.parse_args()
    if min(args.batch, args.timeout) <= 0 or args.batch > 256:
        parser.error("positive timeout and batch size between 1 and 256 are required")
    args.suite, args.out = args.suite.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    lock = (args.out / "worker.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if os.nice(0) < 15:
        os.nice(15 - os.nice(0))
    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    groups, excluded = eligible(roster(args.suite))
    binaries = {v: digest(args.suite / f"gles{v}" / f"deqp-gles{v}") for v in VERSIONS}
    baseline = json.loads((ROOT / "reports/gles-coverage.json").read_text())
    if binaries != baseline["binary_sha256"]:
        parser.error("unexpected dEQP GLES binaries")
    manifest = dict(revision=REV, binaries=binaries, lp_num_threads=1, display=DISPLAY,
                    excluded=Counter(excluded.values()),
                    cases={g: len(ns) for g, ns in groups.items()},
                    names_sha256=hashlib.sha256("\n".join(n for ns in groups.values()
                                                         for n in ns).encode()).hexdigest())
    path = args.out / "manifest.json"
    if path.exists() and json.loads(path.read_text()) != manifest:
        parser.error("catalogue changed, use a new output directory")
    write_json(path, manifest)
    with gzip.open(args.out / "excluded.csv.gz", "wt", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("name", "reason"))
        writer.writerows(excluded.items())
    job = Journal(args, groups, excluded)
    if not args.report:
        try:
            job.run(groups)
        except KeyboardInterrupt:
            print("Stopped. Restart with the same arguments to resume.", flush=True)
            raise SystemExit(130)
    print(job.summary.read_text())


if __name__ == "__main__":
    main()
