#!/usr/bin/env python3
"""Supplemental BDA relocation check on trusted vk_groups.py --keep captures.

The Linux llvmpipe single-buffer test maps a complete object, queries its
address, uploads a tree of pointers into that same object and flushes it.
Replay stays in the vendor player. A test layer replaces the old base in
selected slots. Results are reported separately from standalone playback.
"""

import argparse
import hashlib
import json
import os
import resource
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import vk_groups


def relocation_plan(trace, dest):
    """Validate the query, complete upload and flush sequence in one calls part."""
    threads, external = vk_groups.full_stream._read(trace)
    if len(threads) != 1 or external:
        raise ValueError("expected one thread with inline updates")
    data = threads[0]
    query = struct.Struct("<IQQIQQQ")
    upload = struct.Struct("<IQQQ")
    flush = struct.Struct("<IQIQQIQQQQI")
    plans = []
    pos = -1
    while (pos := data.find(struct.pack("<I", 0x04000176), pos + 1)) >= 0:
        if pos % 4 or len(data) - pos < query.size + upload.size:
            continue
        # vkGetBufferDeviceAddress, then one mapped write. Earlier repeated
        # queries for the same VkBuffer do not carry an upload.
        _, dev, info, tag, chain, buf, base = query.unpack_from(data, pos)
        op, mapping, offset, size = upload.unpack_from(data, pos + query.size)
        if tag != 1000244001 or op != 0x04020003:
            continue
        start = pos + query.size + upload.size
        end = start + size
        if (
            not dev
            or not info
            or chain
            or not buf
            or not base
            or mapping != base
            or offset
            or not 0 < size <= 16 << 20
            or size % 8
            or end + flush.size > len(data)
        ):
            raise ValueError("expected one zero-offset, directly mapped llvmpipe buffer")
        op, device, n, ptr, count, kind, chain, mem, offset, length, result = flush.unpack_from(
            data, end
        )
        if (
            (op, device, n, count, kind, chain, offset, result)
            != (0x04000019, dev, 1, 1, 6, 0, 0, 0)
            or not ptr
            or not mem
            or length not in (size, 2**64 - 1)
        ):
            raise ValueError("missing complete flush after BDA upload")
        binding = struct.pack("<IQQQQI", 0x0400001D, dev, buf, mem, 0, 0)
        if data.rfind(binding, 0, pos) < 0:
            raise ValueError("device address does not belong to flushed memory")
        slots = [
            i * 8
            for i, (word,) in enumerate(struct.iter_unpack("<Q", data[start:end]))
            if base <= word < base + size
        ]
        if not slots:
            raise ValueError("no interior pointers in mapped upload")
        plans.append((base, size, len(slots), *slots))
        pos = end + flush.size - 1
    if not plans:
        raise ValueError("missing query/upload/flush sequence")
    dest.write_text("".join(" ".join(map(str, row)) + "\n" for row in plans))
    return len(plans), sum(row[2] for row in plans)


def compile_layers(work):
    for src, manifest, output in (
        (HERE / "relocate.cpp", HERE / "relocate.json", "libbda.so"),
        (vk_groups.OB / "observe.cpp", vk_groups.OB / "observe.json", "libcscheck.so"),
    ):
        shutil.copyfile(manifest, work / manifest.name)
        subprocess.run(
            [
                "g++",
                "-std=c++17",
                "-fPIC",
                "-shared",
                "-Wl,-Bsymbolic",
                "-Wall",
                "-Wextra",
                "-Werror",
                src,
                "-o",
                work / output,
            ],
            check=True,
        )


def changed_trace(source, work, names):
    """Follow x.c[0].c[0] in the depth-2 std140 vertex test and flip a[0]."""
    if names != [
        "dEQP-VK.binding_model.buffer_device_address.set3.depth2.basessbo.load.store.single.std140.vert"
    ]:
        raise ValueError("input mutation requires the depth-2 vertex control alone")
    base, size, count, *slots = map(int, (work / "mtk.plan").read_text().split())
    header = struct.pack("<IQQQ", 0x04020003, base, 0, size)
    raw = bytearray((source / "events").read_bytes())
    if raw.count(header) != 1 or count != 12 or size != 1664:
        raise ValueError("unexpected vertex upload layout")
    start = raw.index(header) + len(header)
    offset = 0
    for _ in range(2):
        if offset + 48 not in slots:
            raise ValueError("missing std140 child address")
        offset = struct.unpack_from("<Q", raw, start + offset + 48)[0] - base
    if offset != 512 or struct.unpack_from("<I", raw, start + offset)[0] != 12:
        raise ValueError("unexpected nested scalar")
    raw[start + offset] ^= 1
    events, trace = work / "changed.events", work / "changed.pvrcbn"
    events.write_bytes(raw)
    vk_groups.full.write(trace, events)
    return trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="retained binding_model failure directory")
    parser.add_argument("--pvr", type=Path, required=True, help="PVRCarbon installation")
    parser.add_argument("--out", type=Path, required=True, help="new results directory")
    parser.add_argument(
        "--check-input",
        action="store_true",
        help="flip a nested scalar in the depth-2 vertex control",
    )
    args = parser.parse_args()
    source, work = args.source.resolve(), args.out.resolve()
    work.mkdir()
    compile_layers(work)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("VK_LAYER_", "VK_ADD_LAYER_", "VK_INSTANCE_LAYERS", "MTK_", "PVRCARBON_")
        )
    }
    env.update(
        LP_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        VK_LAYER_PATH=str(work),
        VK_INSTANCE_LAYERS="VK_LAYER_MTK_bda_relocate:" + vk_groups.LAYER,
    )
    player = args.pvr.resolve() / "Player/Linux_x86_64/PVRCarbonPlayer"
    names = (source / "native.list").read_text().splitlines()
    if not names or not all(
        name.startswith("dEQP-VK.binding_model.buffer_device_address.") and ".single." in name
        for name in names
    ):
        raise ValueError("expected single-buffer BDA tests")
    report = {"assisted_only": True, "cases": names, "traces": {}}
    for key in ["mtk", "pvr", "changed"] if args.check_input else ["mtk", "pvr"]:
        trace = (
            changed_trace(source, work, names) if key == "changed" else source / (key + ".pvrcbn")
        )
        plan = work / (key + ".plan")
        updates, pointers = relocation_plan(trace, plan)
        if updates != len(names):
            raise ValueError("expected exactly one flush per case")
        out = "assisted_" + key
        log = work / (out + ".log")
        with log.open("wb") as f:
            subprocess.run(
                [player, "--offscreen", trace],
                env=dict(env, MTK_BDA_PLAN=str(plan), MTK_CS_READBACK=str(work / (out + ".raw"))),
                stdout=f,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=240,
            )
        text = log.read_text(errors="replace")
        if (
            "File loading has finished (0 errors, 0 warnings)" not in text
            or "PVRCarbon|Finished" not in text
            or "PVRCarbon|ERROR:" in text
            or f"MTK BDA relocated {pointers} pointers in {updates} uploads" not in text
        ):
            raise ValueError("incomplete vendor replay")
        report["traces"][key] = {
            "uploads": updates,
            "relocated_pointers": pointers,
            "pvrcbn_sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
        }

    # The comparison runs only after both vendor replays have finished.
    for key in ("native", "mtk", "pvr"):
        if (source / (key + ".list")).read_text().splitlines() != names or vk_groups.batch_status(
            source / (key + ".qpa"), names
        ) != ["Pass"] * len(names):
            raise ValueError("missing successful dEQP execution")
    counts, native = vk_groups.readbacks(source, "native", names)
    if not all(counts):
        raise ValueError("no native readbacks")
    report["readbacks"] = sum(counts)
    report["framed_bytes"] = sum(map(len, native))
    report["sha256"] = {}
    for key in ("native", "pvr", "mtk", "mtkplay", "assisted_mtk", "assisted_pvr"):
        folder = work if key.startswith("assisted_") else source
        if key in ("native", "pvr", "mtk"):
            actual_counts, played = vk_groups.readbacks(folder, key, names)
        else:
            actual_counts, played = vk_groups.readbacks(folder, key, names, counts)
        if actual_counts != counts or played != native:
            raise ValueError(f"{key} output differs from native")
        report["sha256"][key] = hashlib.sha256(b"".join(played)).hexdigest()
    report["different_bits"] = 0
    if args.check_input:
        normal = (work / "assisted_mtk.raw").read_bytes()
        changed = (work / "assisted_changed.raw").read_bytes()
        if (
            (work / "changed.plan").read_bytes() != (work / "mtk.plan").read_bytes()
            or normal != struct.pack("<Q", 256) + struct.pack("<I", 1) * 64
            or changed != struct.pack("<Q", 256) + bytes(256)
        ):
            raise ValueError("changing the nested scalar did not produce the expected output")
        report["input_control"] = {
            "offset": 512,
            "before": 12,
            "after": 13,
            "different_bits": 64,
            "changed_sha256": hashlib.sha256(changed).hexdigest(),
        }
    (work / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"{len(names)} assisted matches, {report['framed_bytes']} bytes including size headers")


if __name__ == "__main__":
    main()
