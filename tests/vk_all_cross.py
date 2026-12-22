#!/usr/bin/env python3
"""Cross-play clean Pass rows from vk_all.py, using one checkpoint writer.

The source directory is read-only. Run with --follow to pick up new atomic
checkpoints while the native job continues. Restart the same command to
resume. Use --retry-errors after fixing a recorder or player. Each output
batches/<family>/<start>.json.gz contains rows keyed by catalogue index
and full name, with SHA-256s of the length-prefixed ranges from vk_groups.probe.
Use --batch 1000 to combine compatible Pass rows across native checkpoints.
Sizes above 512 use large recordings and automatically isolate failures.
Use --jobs 2, 3 or 4 to run concurrent ordinary probes or singleton retries.
Only the parent writes checkpoints, sorted by catalogue index. Bulk matches
are published before pending singletons. Explicit retries and large copies run alone.
Temporary recordings are deleted after each probe. Binary shader cases
with a verified vendor diagnostic carry an additional vendor_self control.
Progress displays this subset separately in vendor_binary_diagnostic_cases.
"""

import argparse
import fcntl
import gzip
import json
import multiprocessing
import os
import re
import resource
import shutil
import signal
import subprocess
import tempfile
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path

import vk_groups as vk
from vk_all import COMPUTE, atomic, batch_length, digest, disposition
from regression_pause import paused, request_pause
from repair_status import FD_CASES, current_verdict, descriptor_layout_readback, descriptor_shader_stage

DIRECTIONS = ("pvr_to_mtk", "mtk_to_pvr")
RETRYABLE = {"cross_error", "native_error", "missing_capture", "missing_replay", "storage_limit"}
MIB = 1 << 20
PROBE_BUDGET = 384 * MIB
MAX_PROBE = 192 * MIB
RANDOM_PREFIX = "dEQP-VK.binding_model.descriptorset_random."
AMBER = set((vk.OB / "amber.txt").read_text().splitlines())
AMBER.discard("dEQP-VK.compute.pipeline.basic.empty_shader")


class StorageLimit(BaseException):
    """Interrupt subprocess.run before a large trace consumes the workspace."""


def needs_initialization(name):
    # In these image-copy dimensions the original destination upload can
    # retain non-deterministic X8 values even in a fresh dEQP process.
    if ".image_to_image" in name and "x8_d24_unorm_pack32" in name:
        return any(d in name for d in (
            ".1d_to_1d.", ".1d_to_3d.", ".2d_to_1d.", ".2d_to_2d.", ".3d_to_1d.", ".3d_to_3d.",
        ))
    # These copies write a stencil plane before the packed D24 plane.
    # Some X8 lanes in the row gaps retain the original host allocation.
    return ".depthstencil_to_buffer" in name and name.endswith((
        ".buffer_offset_d24_unorm_s8_uint_SD",
        ".buffer_offset_d24_unorm_s8_uint_SD_combined",
    ))


def large_copy(name):
    return ".use_after_copy." in name and ".1024x1024x" in name


def probe_allowance(names, reserved):
    # Five readbacks, two archives and uncompressed Vulkan data coexist.
    # A two-layer MSAA case alone used 893 MiB. Keep the larger allowance
    # local to one large copy. The live free-space guard still applies.
    if len(names) == 1 and large_copy(names[0]):
        return min(1280 * MIB, 1536 * MIB - reserved)
    return min(MAX_PROBE, PROBE_BUDGET - reserved)


def isolated(name):
    # An invalid ignored pointer may abort a recorder for the entire batch.
    # X8_D24 image copies and blits can retain batch-dependent X8 values.
    # Run these in fresh processes. Keep all bytes, including the unused X8.
    # Attribute external-memory playback diagnostics to a single capture.
    if (large_copy(name) or name in FD_CASES or descriptor_layout_readback(name) or descriptor_shader_stage(name)
            or name.startswith("dEQP-VK.api.command_buffers.")):
        return True
    # Ordinary probes don't initialize recycled padding. The bulk planner
    # may combine these cases with explicit lavapipe initialization.
    if name.startswith(RANDOM_PREFIX):
        return True
    # The compute shader writes one word of a mapped 256-byte allocation.
    # Reuse within a process can change untouched bytes. Compare them all.
    if name.startswith("dEQP-VK.binding_model.descriptor_copy.compute."):
        return True
    if "x8_d24_unorm_pack32" in name:
        return any(
            op in name
            for op in (".blit_image.", ".image_to_image", ".buffer_to_depthstencil", ".depthstencil_to_buffer")
        )
    return ".depthstencil_to_buffer" in name and (
        "d24_unorm_s8_uint" in name or "buffer_offset_d32_sfloat_s8_uint" in name
    )


def allocated(folder):
    # Vendor scratch parts are sparse files. Ignore logical lengths and
    # never follow the Vulkan data symlink into the source directory.
    size = 0
    with os.scandir(folder) as entries:
        for entry in entries:
            size += entry.stat(follow_symlinks=False).st_blocks * 512
            if entry.is_dir(follow_symlinks=False):
                size += allocated(entry.path)
    return size


def setup(args):
    native = args.native / "index.json"
    manifest = json.loads(native.read_text())
    config = manifest["config"]
    if config["revision"] != vk.REV or config["deqp_sha256"] != digest(args.deqp):
        raise ValueError("native dEQP build mismatch")
    args.data = Path(config["data"])
    if not args.data.is_dir():
        raise ValueError("native Vulkan data unavailable")
    if config["driver"] != os.getenv("VK_DRIVER_FILES", os.getenv("VK_ICD_FILENAMES")):
        raise ValueError("native Vulkan driver selection mismatch")
    if not all(re.fullmatch("[a-zA-Z0-9_]+", g) for g in manifest["families"]):
        raise ValueError("invalid family")
    identity = {
        "native_index_sha256": digest(native),
        "revision": vk.REV,
        "deqp_sha256": config["deqp_sha256"],
        "driver": config["driver"],
        "pvr_player_sha256": digest(args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer"),
        "pvr_layer_sha256": digest(args.pvr / "Recorder/Vk/Linux_x86_64/libVkLayer_PowerVR_carbon.so"),
    }
    index = args.out / "index.json"
    work = args.out / "work"
    if index.exists():
        if json.loads(index.read_text()) != identity:
            raise ValueError("native index or environment changed, use a new output directory")
        # Only remove interrupted probe directories owned by this run.
        if not work.is_symlink():
            for stale in work.glob("tmp????????"):
                if stale.is_dir() and not stale.is_symlink():
                    shutil.rmtree(stale)
    elif work.exists() or (args.out / "batches").exists():
        raise ValueError("choose a new cross-play output directory")
    if work.is_symlink():
        raise ValueError("work directory cannot be a symlink")
    if getattr(args, "bulk_work", None):
        # Use a namespace tied to this output and its held parent lock.
        # Never remove temp files belonging to another regression.
        key = sha256(os.fsencode(args.out)).hexdigest()[:16]
        args.bulk_work = args.bulk_work / f"vk-cross-{key}"
        args.bulk_work.mkdir(mode=0o700, exist_ok=True)
        stat = args.bulk_work.lstat()
        if args.bulk_work.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise ValueError("bulk working directory is not private")
        for stale in args.bulk_work.glob("tmp????????"):
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
    atomic(index, identity)
    work.mkdir(exist_ok=True)
    for kind, opts in (("observer", []), ("amber", ["-DMTK_CS_AMBER"])):
        obs = args.out / kind
        obs.mkdir(exist_ok=True)
        shutil.copyfile(vk.OB / "observe.json", obs / "observe.json")
        subprocess.run(
            [
                "g++",
                "-std=c++17",
                "-shared",
                "-fPIC",
                "-Wl,-Bsymbolic",
                *opts,
                vk.OB / "observe.cpp",
                "-o",
                obs / "libcscheck.so",
            ],
            check=True,
        )
    return manifest


def clean_rows(path, group, total):
    data = json.loads(gzip.decompress(path.read_bytes()))
    names = {}
    last = -1
    for index, name, status, reason in data["rows"]:
        if not (
            last < index < total
            and name.startswith("dEQP-VK." + group + ".")
            and not re.search(r"[\s*?]", name)
        ):
            raise ValueError(f"invalid native row in {path}")
        last = index
        if status == "Pass" and not reason and not disposition(name):
            names[index] = name
    if len(set(names.values())) != len(names):
        raise ValueError(f"duplicate native pass in {path}")
    return names


def classify(row):
    if row["status"] == "skip":
        row["status"] = "observer_unsupported"
    if row["status"] != "failed":
        return
    if any("error" not in row[d] and not row[d]["match"] for d in DIRECTIONS):
        row["status"] = "mismatch"
    elif any("missing capture output" in row[d].get("error", "") for d in DIRECTIONS):
        row["status"] = "missing_capture"
    elif any("unpack_from requires a buffer" in row[d].get("error", "") for d in DIRECTIONS):
        row["status"] = "missing_replay"
    else:
        row["status"] = "cross_error"


def probe(args, names, amber, allowance):
    scratch = getattr(args, "bulk_work", None) if len(names) > 1 else None
    with tempfile.TemporaryDirectory(dir=scratch or args.out / "work") as folder:
        work = Path(folder)

        def guard(*_):
            try:
                used = allocated(work)
            except FileNotFoundError:
                return  # A transient recorder part was just removed.
            if used > allowance or shutil.disk_usage(work).free < (1024 if scratch else 640) * MIB:
                raise StorageLimit

        # BaseException escapes the per-direction Exception handlers. The
        # subprocess context kills/waits for its child before cleanup.
        old = signal.signal(signal.SIGALRM, guard)
        signal.setitimer(signal.ITIMER_REAL, 0.12, 0.12)
        try:
            initialize = len(names) == 1 and needs_initialization(names[0])
            return vk.probe(
                args, work, names, force_amber=amber, check_vendor_binary=True,
                bda_placement=names[0].startswith(vk.BDA_PREFIX),
                initialize_host=initialize, mtk_only=args.mtk_only_unimplemented,
                initialize_lvp=len(names) > 1 and names[0].startswith(RANDOM_PREFIX),
                disable_tcache=initialize and ".image_to_image" in names[0],
            )
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)


def summary(counts, cs):
    return {"checked": counts.total(), "status": dict(counts), "cs_by_name": dict(cs)}


def retry_indices(done, statuses, prefix=""):
    """Keep unrelated historical errors intact during a focused repair."""
    return {i for i, row in done.items()
            if row["status"] in statuses and row["case"].startswith(prefix)}


def select_batch(pending, retry, size, retry_batch):
    # Do not attribute a binary-shader driver diagnostic
    # to neighboring SPIR-V cases. Retry in isolation by
    # default, optionally grouping known related errors.
    again = pending[0][0] in retry
    binary = ".shader_object_binary." in pending[0][1]
    tracking = vk.memory_tracking(pending[0][1])
    limit = min(size, retry_batch) if again else size
    if isolated(pending[0][1]):
        limit = 1
    limit = batch_length(pending[:limit], cross=True)
    selection = []
    for item in pending[:limit]:
        if (
            (item[0] in retry) != again
            or (".shader_object_binary." in item[1]) != binary
            or vk.memory_tracking(item[1]) != tracking
            or (selection and isolated(item[1]))
        ):
            break
        selection.append(item)
    return selection


def plan_window(pending, retry, size, retry_batch, jobs, reserved, free):
    """Split only at the same boundaries as the serial runner."""
    first = select_batch(pending, retry, size, retry_batch)
    if (jobs == 1 or retry or reserved > MAX_PROBE
            or free < 768 * MIB + PROBE_BUDGET or large_copy(first[0][1])):
        return [first]
    window = [first]
    offset = len(first)
    while len(window) < jobs and offset < len(pending):
        if large_copy(pending[offset][1]):
            break
        batch = select_batch(pending[offset:], retry, size, retry_batch)
        window.append(batch)
        offset += len(batch)
    # Independent singletons have very different runtimes. Keep feeding
    # vacant slots within the same checkpoint without merging their traces.
    if len(window) == jobs and all(len(b) == 1 and isolated(b[0][1]) for b in window):
        for item in pending[offset:]:
            if large_copy(item[1]) or not isolated(item[1]):
                break
            window.append([item])
    return window


def timed_probe(args, selection, amber, allowance):
    start = time.monotonic()
    try:
        rows = probe(args, [name for _, name in selection], amber, allowance)
    except StorageLimit:
        rows = None
    return rows, time.monotonic() - start


def execute_window(args, pool, window, amber, reserved):
    """Workers own only private trace directories and their process-local SIGALRM.

    Keep at most one extra wave of completed singletons behind a slow probe.
    The parent only publishes the ordered prefix. Drain concurrent probes
    before retrying a capped probe at full serial budget.
    """
    width = min(args.jobs, len(window)) if pool is not None else 1
    allowance = (PROBE_BUDGET - reserved) // width
    queue = deque()
    active = set()
    for i, selection in enumerate(window):
        if i and paused():
            return
        rows = None
        if width > 1:
            while not queue or queue[0] in active:
                start = i + len(queue)
                slots = min(width - len(active), 2 * width - len(queue))
                if slots and start < len(window) and (not start or (
                        not paused() and shutil.disk_usage(args.out).free >= 768 * MIB + PROBE_BUDGET)):
                    for batch in window[start:start + slots]:
                        future = pool.submit(timed_probe, args, batch, amber, allowance)
                        queue.append(future)
                        active.add(future)
                if not active:
                    return  # No probes left. Recheck disk space in the parent.
                _, active = wait(active, return_when=FIRST_COMPLETED)
            rows, elapsed = queue.popleft().result()
            if rows is None:
                wait(active)
                active.clear()
        if rows is None:
            names = [name for _, name in selection]
            rows, elapsed = timed_probe(args, selection, amber, probe_allowance(names, reserved))
        yield selection, rows, elapsed
        if rows is None:
            return


def bulk_key(name):
    """Separate incompatible observer, allocator and capture policies."""
    random = name.startswith(RANDOM_PREFIX)
    return (name in AMBER or name.startswith("dEQP-VK.graphicsfuzz."), random,
            vk.memory_tracking(name), name.startswith(vk.BDA_PREFIX),
            ".shader_object_binary." in name, name.startswith("dEQP-VK.api.copy_and_blit.core.use_after_copy."))


def bulk_singleton(name):
    # Only individual recordings can prove an unsupported call. Other random
    # descriptor sets can share an initialized lavapipe allocation policy.
    if name.startswith(RANDOM_PREFIX):
        return bool(vk.known_vendor_gap(name))
    return isolated(name) or (name.startswith("dEQP-VK.binding_model.descriptor_buffer.")
                              and ".multiple." in name)


def bulk_plans(entries, size):
    """Stream one family, keeping a destination for every native index.

    Interspersed template candidates don't fragment a thousand-case recording.
    Bound the singleton queue too, including families with no batchable cases.
    """
    batch, singles, owners = [], [], {}
    mode = last = None
    for i, name, dest in entries:
        if last is not None and i <= last:
            raise ValueError("overlapping native checkpoints")
        last = i
        key = bulk_key(name)
        if owners and (key != mode or len(batch) == size or len(singles) == size):
            yield batch, singles, owners, mode[0]
            batch, singles, owners = [], [], {}
        mode = key
        owners[i] = dest
        (singles if bulk_singleton(name) else batch).append((i, name))
    if owners:
        yield batch, singles, owners, mode[0]


def verified_batch_row(row):
    if row["status"] == "no_readback":
        return (row.get("native") == "Pass" and not row.get("readbacks")
                and not any(d in row for d in DIRECTIONS))
    return current_verdict(row) == "both"


def bulk_results(args, pool, batch, singles, amber, budget):
    """Try compatible cases together. Only the parent writes final results.

    A complete set of ranges permits per-case attribution. A failed process,
    truncated stream or exhausted storage budget requires smaller probes.
    """
    def attempt(items):
        if paused():
            return
        if len(items) == 1:
            singles.append(items[0])
            return
        reserved = budget()
        allowance = (2048 * MIB if getattr(args, "bulk_work", None)
                     else probe_allowance([n for _, n in items], reserved))
        print("Vulkan capture", len(items), "cases", items[0][0], "to", items[-1][0], flush=True)
        rows, elapsed = timed_probe(args, items, amber, allowance)
        good, bad = [], []
        if rows is not None:
            for item, row in zip(items, rows, strict=True):
                if row["case"] != item[1]:
                    raise ValueError("unexpected probe row")
                classify(row)
                row["probe_batch_size"] = len(items)
                (good if verified_batch_row(row) else bad).append((item, row))
        if bad or rows is None:
            family = items[0][1].split(".")[1]
            folder = args.out / "bulk-failures" / family
            folder.mkdir(parents=True, exist_ok=True)
            archive = folder / f"{items[0][0]:08d}-{time.time_ns()}.json.gz"
            atomic(archive,
                   dict(indices=[i for i, _ in items], seconds=round(elapsed, 3),
                        storage_limit=rows is None, failures=[r for _, r in bad]))
            budget(archive.stat().st_blocks * 512)
        print("Vulkan capture checked", len(good), "of", len(items), "in", round(elapsed, 2), "s", flush=True)
        if good:
            yield [item for item, _ in good], [row for _, row in good], elapsed
        if rows is None or any(row["status"] in RETRYABLE for _, row in bad):
            retry = items if rows is None else [item for item, _ in bad]
            if len(retry) > 1:
                middle = len(retry) // 2
                yield from attempt(retry[:middle])
                yield from attempt(retry[middle:])
                return
        singles.extend(item for item, _ in bad)

    while batch:
        length = batch_length(batch, cross=True)
        yield from attempt(batch[:length])
        batch = batch[length:]
    singles.sort()
    while singles and not paused():
        reserved = budget()
        free = shutil.disk_usage(args.out).free
        # Retain the existing single-probe storage/parallelism limits. Never
        # group individual retries back into the recording that just failed.
        window = plan_window(singles, set(), 1, 1, args.jobs if pool else 1, reserved, free)
        for selection, result, elapsed in execute_window(args, pool, window, amber, reserved):
            if result is None:
                budget()
                result = [dict(case=selection[0][1], status="storage_limit")]
            yield selection, result, elapsed
            singles.pop(0)


def run(args, manifest, pool=None):
    families = manifest["families"]
    statuses = {g: Counter() for g in families}
    cs = Counter()
    vendor_self = Counter()
    directions = {d: Counter() for d in DIRECTIONS}
    seen = {}
    reserved = allocated(args.out)
    last_update = 0.0

    def update(rows, group, delta=1):
        for row in rows:
            key = row["status"]
            statuses[group][key] += delta
            if COMPUTE.search(row["case"].lower()):
                cs[key] += delta
            if "diagnostic" in row.get("vendor_self", {}):
                vendor_self[key] += delta
            for d in DIRECTIONS:
                if d in row:
                    side = row[d]
                    result = "error" if "error" in side else ("pass" if side["match"] else "mismatch")
                    directions[d][result] += delta

    # Seed the totals before any selective retry, including later groups.
    for dest in (args.out / "batches").glob("*/*.json.gz"):
        group = dest.parent.name
        if group not in families or not (args.native / "batches" / group / dest.name).is_file():
            raise ValueError(f"missing native checkpoint for {dest}")
        update(json.loads(gzip.decompress(dest.read_bytes()))["rows"], group)

    def save(current=None):
        nonlocal last_update
        last_update = time.monotonic()
        source = json.loads((args.native / "progress.json").read_text())
        counts = sum(statuses.values(), Counter())
        total = source["all"]["native"].get("Pass", 0)
        state = dict(
            updated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            current=current,
            native_pass=total,
            pending=max(0, total - counts.total()),
            **summary(counts, +cs),
            vendor_binary_diagnostic_cases=dict(+vendor_self),
            directions={d: dict(+c) for d, c in directions.items()},
            families={
                g: {
                    "native_pass": source["families"][g]["native"].get("Pass", 0),
                    "checked": c.total(),
                    "status": dict(+c),
                }
                for g, c in statuses.items()
            },
        )
        atomic(args.out / "progress.json", state)
        print(state["updated_utc"], current or "caught up", counts.total(), dict(counts), flush=True)

    def budget(extra=0):
        nonlocal reserved
        reserved += extra
        if shutil.disk_usage(args.out).free < 768 * MIB or reserved > 320 * MIB:
            save(group)
            raise OSError("cross-play disk budget low, stopping before next batch")
        return reserved

    def load_checkpoint(path, group):
        clean = clean_rows(path, group, manifest["counts"][group])
        dest = args.out / "batches" / group / path.name
        saved = json.loads(gzip.decompress(dest.read_bytes())) if dest.exists() else {}
        rows = saved.get("rows", [])
        done = {r["index"]: r for r in rows}
        if len(done) != len(rows) or any(clean.get(i) != r["case"] for i, r in done.items()):
            raise ValueError(f"stale cross checkpoint: {dest}")
        return clean, dest, saved, done

    def write_checkpoint(dest, saved, rows, elapsed):
        nonlocal reserved
        saved.update(group=dest.parent.name, rows=rows, seconds=round(saved.get("seconds", 0) + elapsed, 3))
        dest.parent.mkdir(exist_ok=True, parents=True)
        previous = dest.stat().st_blocks if dest.exists() else 0
        atomic(dest, saved)
        reserved += (dest.stat().st_blocks - previous) * 512

    def fresh_entries(source, group):
        for path in sorted(source.glob("*.json.gz")):
            if paused():
                return
            stat = path.stat()
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if seen.get(path) == stamp:
                continue
            clean, dest, _, done = load_checkpoint(path, group)
            for i, name in clean.items():
                if i not in done:
                    yield i, name, dest
            seen[path] = stamp

    def publish_bulk(selection, result, elapsed, owners):
        parts = {}
        for (i, name), row in zip(selection, result, strict=True):
            if row["case"] != name:
                raise ValueError("unexpected probe row")
            row["index"] = i
            classify(row)
            parts.setdefault(owners[i], []).append(row)
        for dest, new in parts.items():
            saved = json.loads(gzip.decompress(dest.read_bytes())) if dest.exists() else {}
            rows = saved.get("rows", []) + new
            if len({r["index"] for r in rows}) != len(rows):
                raise ValueError(f"duplicate cross-play result: {dest}")
            rows.sort(key=lambda r: r["index"])
            write_checkpoint(dest, saved, rows, elapsed * len(new) / len(result))
            update(new, group)
        save(group)
        for row in result:
            if not verified_batch_row(row) and current_verdict(row) not in (
                    "vendor_fd_play_unimplemented", "vendor_layout_play_unimplemented", "mtk_only"):
                request_pause(row["case"], row["status"])

    # Resolve outstanding technical failures first, before the longer queue
    # of mismatches or fresh cases. Run this pass just once per invocation.
    errors_only = args.retry_errors
    while True:
        for group in ("compute", *(g for g in families if g != "compute")):
            source = args.native / "batches" / group
            if args.batch > 512 and not (errors_only or args.retry_only or args.retry_mismatches):
                entries = fresh_entries(source, group)
                for batch, singles, owners, amber in bulk_plans(entries, args.batch):
                    for selection, result, elapsed in bulk_results(args, pool, batch, singles, amber, budget):
                        publish_bulk(selection, result, elapsed, owners)
                        if paused():
                            return
                if paused():
                    save(group)
                    return
                continue
            checkpoints = (args.out / "batches" / group) if errors_only or args.retry_only else source
            for checkpoint in sorted(checkpoints.glob("*.json.gz"), reverse=errors_only):
                path = source / checkpoint.name
                stat = path.stat()
                stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
                if seen.get(path) == stamp:
                    continue
                clean, dest, saved, done = load_checkpoint(path, group)
                retry = set()
                if errors_only:
                    retry = retry_indices(done, RETRYABLE, args.retry_prefix)
                else:
                    if path not in seen and args.retry_mismatches:
                        retry = retry_indices(done, {"mismatch"}, args.retry_prefix)
                    seen[path] = stamp
                todo = [
                    (i, n)
                    for i, n in clean.items()
                    if (not errors_only and not args.retry_only and i not in done) or i in retry
                ]
                for amber in (False, True):
                    pending = [
                        (i, n) for i, n in todo if (n in AMBER or group == "graphicsfuzz") == amber
                    ]
                    size = args.batch
                    while pending:
                        if not args.retry_only and paused():
                            save(group)
                            return
                        budget()
                        window = plan_window(pending, retry, size, args.retry_batch,
                                             args.jobs if pool is not None else 1,
                                             reserved, shutil.disk_usage(args.out).free)
                        for selection, result, elapsed in execute_window(args, pool, window, amber, reserved):
                            if result is None:
                                if shutil.disk_usage(args.out).free < 768 * MIB:
                                    save(group)
                                    raise OSError("disk space low, resume when available")
                                if len(selection) > 1:
                                    size = len(selection) // 2
                                    break
                                result = [{"case": selection[0][1], "status": "storage_limit"}]
                            for (i, name), row in zip(selection, result, strict=True):
                                if row["case"] != name:
                                    raise ValueError("unexpected probe row")
                                row["index"] = i
                                classify(row)
                                if i in retry:
                                    update([done[i]], group, -1)
                                    saved.setdefault("previous", []).append(done[i])
                                done[i] = row
                            update(result, group)
                            write_checkpoint(dest, saved, [done[i] for i in sorted(done)], elapsed)
                            pending = pending[len(selection) :]
                            save(group)
                            if not args.retry_only:
                                for row in result:
                                    if (row["status"] not in ("pass", "no_readback")
                                            and current_verdict(row) not in (
                                                "vendor_fd_play_unimplemented", "vendor_layout_play_unimplemented",
                                                "mtk_only",
                                            )):
                                        request_pause(row["case"], row["status"])
                            if not args.retry_only and paused():
                                return
                if time.monotonic() - last_update > 30:
                    save(group)
        if errors_only:
            errors_only = False
            continue
        save()
        state = json.loads((args.native / "progress.json").read_text())
        if not args.follow or (state["current"] is None and len(seen) == state["batches"]):
            return
        time.sleep(15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path)
    parser.add_argument("--deqp", type=Path, required=True)
    parser.add_argument("--pvr", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1,
                        help="concurrent Vulkan cross-play probes per checkpoint (default: 1)")
    parser.add_argument("--mtk-only-unimplemented", action="store_true",
                        help="verify MTK capture and self-play for confirmed unsupported vendor calls")
    parser.add_argument("--batch", type=int, default=48)
    parser.add_argument("--bulk-work", type=Path,
                        help="private temporary storage for multi-case captures with --batch 513..1000")
    parser.add_argument("--timeout", type=int, default=360)
    parser.add_argument("--follow", action="store_true")
    parser.add_argument(
        "--retry-only",
        action="store_true",
        help="only recheck previously saved failures, then stop without running new cases",
    )
    parser.add_argument(
        "--retry-errors",
        action="store_true",
        help="retry technical errors, retaining prior results",
    )
    parser.add_argument("--retry-batch", type=int, default=1, help="maximum retry batch size")
    parser.add_argument("--retry-prefix", default="", help="limit --retry-only to case names starting with this prefix")
    parser.add_argument(
        "--retry-mismatches",
        action="store_true",
        help="re-record and compare prior mismatches, retaining their hashes and diagnostics",
    )
    args = parser.parse_args()
    if args.retry_prefix and not args.retry_only:
        parser.error("--retry-prefix requires --retry-only")
    if args.retry_only and (args.follow or not (args.retry_errors or args.retry_mismatches)):
        parser.error("--retry-only requires retry selection and precludes --follow")
    if not (1 <= args.batch <= 1000 and args.timeout > 0 and 1 <= args.retry_batch <= args.batch):
        parser.error("invalid batch or timeout")
    if args.bulk_work:
        if args.batch <= 512:
            parser.error("--bulk-work requires --batch above 512")
        args.bulk_work = args.bulk_work.resolve()
        args.bulk_work.mkdir(mode=0o700, parents=True, exist_ok=True)
    for k in ("native", "deqp", "pvr", "out"):
        setattr(args, k, getattr(args, k).resolve())
    if args.native == args.out:
        parser.error("choose an independent output directory")
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.nice(0) < 15:
            os.nice(15 - os.nice(0))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.environ.pop("LD_PRELOAD", None)
        os.environ.update(
            LP_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MESA_SHADER_CACHE_DIR=str(args.out / "cache"),
            MESA_SHADER_CACHE_MAX_SIZE="16M",
        )
        if shutil.disk_usage(args.out).free < 768 * MIB:
            raise OSError("less than 768 MiB available")
        manifest = setup(args)
        parallel = args.jobs > 1 and not (args.retry_only or args.retry_errors or args.retry_mismatches)
        # Spawn after setup so no worker inherits the checkpoint lock.
        with (ProcessPoolExecutor(max_workers=args.jobs, mp_context=multiprocessing.get_context("spawn"))
              if parallel else nullcontext()) as pool:
            run(args, manifest, pool)


if __name__ == "__main__":
    main()
