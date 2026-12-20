#!/usr/bin/env python3
"""Supplemental Vulkan ray_query playback on trusted vk_groups.py --keep artifacts."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess
import sys

from empty import normalize

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import vk_groups


def compile_layers(work):
    for src, manifest, so in [(HERE / "relocate.cpp", HERE / "relocate.json", "librelocate.so"),
                              (vk_groups.OB / "observe.cpp", vk_groups.OB / "observe.json", "libcscheck.so")]:
        shutil.copyfile(manifest, work / manifest.name)
        subprocess.run(["g++", "-std=c++17", "-fPIC", "-shared", "-Wl,-Bsymbolic",
                        "-Wall", "-Wextra", "-Werror", src, "-o", work / so], check=True)


def plan(text, path):
    """Record AS identities by creation ordinal, handling handle reuse."""
    active = {}
    rows = []
    updates = words = 0
    with text.open() as source:
        for line in source:
            if " vkCreateAccelerationStructureKHR(" in line:
                match = re.search(r"size = (\d+), type = VK_ACCELERATION_STRUCTURE_TYPE_(\w+)_KHR.*"
                                  r"pAccelerationStructure -> (0x\w+)\) ==> VK_SUCCESS", line)
                if not match or match[3] in active:
                    raise ValueError("unsupported AS creation")
                size, kind, key = match.groups()
                active[key] = len(rows)
                rows.append([int(size), {"TOP_LEVEL": 0, "BOTTOM_LEVEL": 1}[kind], 0])
            elif " vkDestroyAccelerationStructureKHR(" in line:
                key = re.search(r"accelerationStructure = (0x\w+)", line)[1]
                if int(key, 16):
                    active.pop(key)
            elif " vkGetAccelerationStructureDeviceAddressKHR(" in line:
                key, address = re.search(r"accelerationStructure = (0x\w+).*==> (\d+)", line).groups()
                row = rows[active[key]]
                if not int(address) or row[2] not in (0, int(address)):
                    raise ValueError("inconsistent address query")
                row[2] = int(address)
            elif " vkCmdUpdateBuffer(" in line:
                length = int(re.search(r"dataSize = (\d+)", line)[1])
                if not 0 < length <= 65536 or length % 8:
                    raise ValueError("expected AS address array")
                updates += 1
                words += length // 8
    path.write_text("".join(f"{size} {kind} {address}\n" for size, kind, address in rows))
    return len(rows), updates, words


def run(args):
    source, work = args.source.resolve(), args.out.resolve()
    work.mkdir()
    compile_layers(work)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("VK_LAYER_", "VK_ADD_LAYER_", "MTK_", "VK_INSTANCE_LAYERS", "PVRCARBON_"))}
    trace = source / "mtk.pvrcbn"
    empty_count = 0
    if args.normalize_empty:
        events = source / "events"
        if events.stat().st_size > 64 << 20:
            raise ValueError("events file too large for empty BLAS normalization")
        new, empty_count = normalize(events.read_bytes())
        if empty_count:
            adjusted = work / "events"
            adjusted.write_bytes(new)
            trace = work / "normalized.pvrcbn"
            vk_groups.full.write(trace, adjusted)
    transcript, table = work / "calls.txt", work / "plan"
    with (work / "export.log").open("wb") as log:
        subprocess.run([args.pvr / "CLI/Linux_x86_64/PVRCarbonToTxt", "--single-line",
                        "-o=" + str(transcript), trace], env=env, check=True,
                       stdout=log, stderr=subprocess.STDOUT, timeout=120)
    creates, updates, words = plan(transcript, table)
    if not updates and not empty_count:
        raise ValueError("no AS address uploads or normalized builds")
    layers = vk_groups.LAYER
    if updates:
        layers = "VK_LAYER_MTK_as_relocate:" + layers
        env["MTK_AS_PLAN"] = str(table)
    env.update(VK_INSTANCE_LAYERS=layers, VK_LAYER_PATH=str(work), LP_NUM_THREADS="1", OMP_NUM_THREADS="1",
               MTK_CS_READBACK=str(work / "assisted.raw"))
    with (work / "play.log").open("wb") as log:
        subprocess.run([args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen", trace],
                       env=env, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=300)
    log = (work / "play.log").read_text(errors="replace")
    if "0 errors" not in log or "PVRCarbon|Finished" not in log or "PVRCarbon|ERROR" in log:
        raise ValueError("vendor playback incomplete")
    if updates and f"AS relocation complete: {creates} creates, {updates} updates, {words} words" not in log:
        raise ValueError("unexpected AS creation or relocation counts")

    # No reference outputs enter the plan, the layer or the replay process.
    names = (source / "mtk.list").read_text().splitlines()
    if names != (source / "native.list").read_text().splitlines():
        raise ValueError("requires a batch of passing cases without skips")
    for tag in ("native", "mtk"):
        if vk_groups.batch_status(source / (tag + ".qpa"), names) != ["Pass"] * len(names):
            raise ValueError("native or capture failure")
    counts, captured = vk_groups.readbacks(source, "mtk", names)
    nc, native = vk_groups.readbacks(source, "native", names)
    _, played = vk_groups.readbacks(work, "assisted", names, counts)
    if counts != nc or not all(counts):
        raise ValueError("inconsistent readback counts")
    results = []
    for i, (name, a, b, c) in enumerate(zip(names, native, captured, played, strict=True)):
        row = dict(case=name, readbacks=counts[i], native_sha256=sha256(a).hexdigest(),
                   capture_sha256=sha256(b).hexdigest(), assisted_sha256=sha256(c).hexdigest(),
                   assisted_match=a == b == c)
        if args.controls:
            control, = json.loads((args.controls / f"{i}.json").read_text())
            if (name, row["native_sha256"]) != (control["case"], control["native_sha256"]):
                raise ValueError("individual case selection or native digest mismatch")
            row["unassisted_mtk_to_pvr"] = control["mtk_to_pvr"]["match"]
            row["unassisted_pvr_to_mtk"] = control["pvr_to_mtk"]["match"]
        results.append(row)
    report = dict(assisted_only=True, normalized_empty_blas=empty_count, as_creations=creates,
                  vkCmdUpdateBuffer_calls=updates, relocated_address_words=words,
                  assisted_batch_sha256=sha256(b"".join(played)).hexdigest(), results=results)
    (work / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    matches = sum(r["assisted_match"] for r in results)
    print(f"assisted {matches}/{len(results)}, {words} relocated addresses, {empty_count} empty BLAS builds")
    if matches != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="retained vk_groups failure directory")
    parser.add_argument("--pvr", type=Path, required=True, help="PVRCarbon installation directory")
    parser.add_argument("--out", type=Path, required=True, help="fresh results directory")
    parser.add_argument("--controls", type=Path, help="matching --batch 1 family directory")
    parser.add_argument("--normalize-empty", action="store_true", help="normalize empty sparse BLAS builds")
    run(parser.parse_args())
