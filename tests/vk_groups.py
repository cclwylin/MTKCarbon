#!/usr/bin/env python3
"""Screen every top-level dEQP Vulkan family, then compare eligible host readbacks.

The run is resumable. Use a fresh directory for a different build or case selection.
Generate the case list from the same executable and matching vulkan/ data directory.
"""

import argparse
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import itertools
import json
import os
from pathlib import Path
import re
import resource
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import full
import full_stream
import vk_output
from repair_status import (
    BDA_PREFIX, FD_CASES, FD_PLAY_ERROR, FD_SELF_ERROR, inline_template_candidate,
    LAYOUT_PLAY_ERROR, LAYOUT_SELF_ERROR, descriptor_layout_readback, descriptor_shader_stage,
    fixed_descriptor_program, template2_case,
)

LAYER = "VK_LAYER_MTK_compute_observer"
OB = ROOT / "tests/deqp_cs"
ORIGIN = "dEQP-VK."
REV = "c9056165c920332b4a208142a567b50b7fe3ed51"
BINARY_DIAGNOSTIC = (
    "PVRCarbon|ERROR: Failed to parse shader: Invalid SPIRV format.. This may affect playback."
)


def check_play_diagnostic(tag, detail, errors, log):
    # Do not let the first diagnostic hide another error in either file.
    if tag not in ("pvrplay", "pvrself"):
        return
    fd, layout = ((FD_PLAY_ERROR, LAYOUT_PLAY_ERROR) if tag == "pvrplay"
                  else (FD_SELF_ERROR, LAYOUT_SELF_ERROR))
    match = fd.fullmatch(detail) or layout.fullmatch(detail)
    if not match:
        return
    followup = f"PVRCarbon|ERROR: Failed to playback call '{match[1]}' (Unimplemented)"
    if (errors != [detail.split(" exit 1 ", 1)[1], followup]
            or "File loading has finished (0 errors, 0 warnings)" not in log or "PVRCarbon|Finished" not in log):
        raise ValueError(f"{tag} incomplete playback log or unexpected diagnostics")


def template_loader_evidence(detail, errors, log, packet, export_log, calls):
    """Require both vendor tools to misread the *same* repeated pData token.

    The packet starts at the offset reported by a completed MTK replay. Do
    not write pointer values or the derived API and call IDs to the journal.
    """
    match = LAYOUT_SELF_ERROR.fullmatch(detail)
    if (not match or len(packet) != 76 or struct.unpack_from("<I", packet)[0] != 0x040002B2
            or struct.unpack_from("<IQ", packet, 20) != (1000545006, 0)):
        raise ValueError("unexpected push template packet")
    token, again, words = struct.unpack_from("<QQQ", packet, 52)
    if not token or again != token or not 2 <= words <= 64 or words % 2:
        raise ValueError("invalid repeated template data")
    extra = ["PVRCarbon|ERROR: File loading has finished (1 error, 0 warnings)",
             f"PVRCarbon|ERROR: * Unrecognised call (Api: {(token >> 24) & 31} Id: {token & 65535})"]
    expected = [detail.split(" exit 1 ", 1)[1],
                f"PVRCarbon|ERROR: Failed to playback call '{match[1]}' (Unimplemented)"]
    last = re.search(r"^#(\d+) Frame 0 Thread \d+ vkCmdPushDescriptorSetWithTemplate2\s*\Z", calls, re.M)
    if (errors != expected + extra or "PVRCarbon|Finished" not in log
            or [line for line in export_log.splitlines() if "PVRCarbon|ERROR:" in line] != extra
            or not last or int(last[1]) <= int(match[1])
            or not re.search(rf"^#{match[1]} Frame 0 Thread \d+ vkGetDescriptorSetLayoutSizeEXT$", calls, re.M)):
        raise ValueError("unconfirmed template loader failure")
    return dict(reason="duplicate_template_data_token", last_exported_call=int(last[1]))


def multiple_shader_checks(text, stage, *, program=None):
    """Count successful checks in the active CTS descriptor shader, before reading any output."""
    unused = re.findall(r"<Text>Unused shaders: (\w+)</Text>", text)
    sections = re.findall(r'<Section Name="(\w+)" Description="Program: \1">(.*?)</Section>', text, re.S)
    if program == stage:
        # Robust and single-resource shaders without an acceleration
        # structure do not compile an alternate program at this stage.
        if unused or "Unused shaders:" in text or any(key == stage + "_as" for key, _ in sections):
            raise ValueError("unexpected alternate descriptor shader")
        active = stage
    else:
        if len(unused) != 1 or unused[0] not in (stage, stage + "_as"):
            raise ValueError("ambiguous descriptor shader selection")
        active = stage + "_as" if unused[0] == stage else stage
        if program and (active != program or sum(k == stage for k, _ in sections) != 1):
            raise ValueError("unexpected active descriptor shader")
    sources = [shader for key, section in sections if key == active
               for shader in re.findall(r"<ShaderSource>(.*?)</ShaderSource>", section, re.S)]
    if len(sources) != 1:
        raise ValueError("missing or duplicate active descriptor shader")
    source = sources[0]
    body = re.findall(r"uvec4 result = uvec4\(0\);(.*?)res_\d+_\d+\.data\[0\] = result\.x;", source, re.S)
    if len(body) != 1:
        raise ValueError("missing descriptor check result")
    # Each generated successful comparison increments x. The CTS loops sample
    # a binding at a fixed stride. Never evaluate source as executable code.
    checks, depth, iterations = 0, 0, 1
    for line in body[0].splitlines():
        line = line.strip()
        if line.startswith("for"):
            loop = re.fullmatch(r"for \(uint i = 0; i &lt; (\d+)u; {1,2}i \+= (\d+)u\) \{", line)
            if not loop or depth or int(loop[1]) not in (16, 512, 1024, 4096) or not int(loop[2]):
                raise ValueError("unrecognized descriptor check loop")
            iterations = len(range(0, int(loop[1]), int(loop[2])))
        if "result.x" in line:
            if line != "result.x += 1;" or not depth:
                raise ValueError("unrecognized descriptor check")
            checks += iterations
        depth += line.count("{") - line.count("}")
        if depth < 0:
            raise ValueError("unbalanced descriptor check block")
        if not depth:
            iterations = 1
    if not checks or depth:
        raise ValueError("incomplete descriptor checks")
    return dict(stage=active, checks=checks, source_sha256=sha256(source.encode()).hexdigest())


def catalogue(path, dest):
    # Store each family separately to avoid materializing millions of rows.
    dest.mkdir()
    counts = Counter()
    output = None
    group = None
    with gzip.open(path, "rb") as source:
        for line in source:
            if not line.startswith(b"TEST: dEQP-VK."):
                continue
            name = line[6:].strip()
            current = name.split(b".", 2)[1].decode()
            if not re.fullmatch("[a-zA-Z0-9_]+", current):
                raise ValueError(current)
            if current != group:
                if output:
                    output.close()
                output = gzip.open(dest / (current + ".gz"), "ab", compresslevel=1)
                group = current
            output.write(name + b"\n")
            counts[group] += 1
    if output:
        output.close()
    (dest / "counts.json").write_text(json.dumps(counts, indent=2) + "\n")
    print(len(counts), "families", sum(counts.values()), "tests")


def batch_status(qpa, names):
    text = qpa.read_text(errors="replace")
    if "#sessionInfo releaseName " + REV not in text:
        raise ValueError("CTS build mismatch")
    found = re.findall(r"^#beginTestCaseResult (\S+)", text, re.M)
    status = re.findall(r'<Result StatusCode="([^"]+)"', text)
    if "#endSession" not in text or found != names or len(status) != len(names):
        raise ValueError("missing or reordered native cases")
    return status


def groups(raw, counts):
    p = 0
    result = []
    for n in counts:
        pieces = []
        for _ in range(n):
            size = struct.unpack_from("<Q", raw, p)[0]
            if not 0 < size <= len(raw) - p - 8:
                raise ValueError("invalid range")
            pieces.append(raw[p : p + 8 + size])
            p += 8 + size
        result.append(b"".join(pieces))
    if p != len(raw):
        raise ValueError("extra output ranges")
    return result


def readbacks(work, tag, names, counts=None):
    idx = work / (tag + ".idx")
    if counts is None:
        log = (work / (tag + ".log")).read_bytes()
        markers = list(re.finditer(rb"Test case '([^']+)'\.\.", log))
        if [m[1].decode() for m in markers] != names:
            raise ValueError("bad progress log")
        positions = [m.end() for m in markers]
        counts = [0] * len(names)
        if idx.is_file():
            for line in idx.read_text().splitlines():
                pos, n = map(int, line.split())
                index = bisect_right(positions, pos) - 1
                if not 0 <= index < len(names) or n <= 0:
                    raise ValueError("invalid test position")
                counts[index] += n
    path = work / (tag + ".raw")
    return counts, groups(path.read_bytes() if path.is_file() else b"", counts)


def memory_tracking(name):
    # Compare can omit equal stores to reused child buffers in a BDA tree.
    if name.startswith(BDA_PREFIX):
        return "page_guard"
    # Compare mode snapshots GPU-written image memory between submits here.
    # PVR's page guard tracks host writes separately from the device contents.
    if name.startswith("dEQP-VK.api.copy_and_blit.core.use_after_copy."):
        return "page_guard"
    return "compare"


def bda_layout(log):
    """Require a complete, ordered trace of imports and actual BDA queries."""
    sizes = []
    queries = 0
    events = re.findall(r"MTK BDA (allocation|query) (\d+) (\d+)\n", log)
    for kind, slot, value in events:
        slot, value = int(slot), int(value)
        if kind == "allocation":
            if slot != len(sizes) or not 0 < value <= 64 << 20:
                raise ValueError("bad BDA allocation sequence")
            sizes.append(value)
        else:
            if slot >= len(sizes) or value >= sizes[slot]:
                raise ValueError("invalid BDA query")
            queries += 1
    verified = re.findall(r"MTK BDA placement verified (\d+) allocations, (\d+) queries", log)
    if not queries or verified != [(str(len(sizes)), str(queries))]:
        raise ValueError("incomplete BDA placement verification")
    return dict(allocations=len(sizes), queries=queries,
                layout_sha256=sha256(json.dumps(events).encode()).hexdigest())


def known_vendor_gap(name):
    if inline_template_candidate(name):
        return "vkUpdateDescriptorSetWithTemplate"
    if name in FD_CASES:
        return "vkGetMemoryFdKHR"
    if descriptor_layout_readback(name) or descriptor_shader_stage(name):
        return "vkGetDescriptorSetLayoutSizeEXT"
    return None


def replayed_command(log, command):
    """Match actual decoded MTK calls, never coincidental bytes inside a blob."""
    opcodes = json.loads((ROOT / "native/opcodes.json").read_text())
    opcode = f"{opcodes[command]:08x}"
    calls = re.findall(r"^(\d+) @\d+ ([a-f0-9]{8})$", log, re.M)
    end = re.findall(r"^MTKCarbon: replayed (\d+) records, 0 presents$", log, re.M)
    if not calls or end != [str(len(calls))] or any(str(i) != n for i, (n, _) in enumerate(calls)):
        raise ValueError("incomplete MTK self replay")
    if command == "vkUpdateDescriptorSetWithTemplate":
        # Ordinary templates remain bidirectional. The replay marker must
        # belong to this opcode, not to an unrelated command in the trace.
        return bool(re.search(rf"^\d+ @\d+ {opcode}\nMTKCarbon: inline uniform template payload$", log, re.M))
    return any(op == opcode for _, op in calls)


def probe(args, work, names, *, force_amber=False, check_vendor_binary=False,
          initialize_host=False, disable_tcache=False, bda_placement=False, mtk_only=False,
          initialize_lvp=False, hash_outputs=False):
    use_amber = force_amber or all(n.startswith("dEQP-VK.graphicsfuzz.") for n in names)
    kind = "amber" if use_amber else "observer"
    rows = {name: dict(case=name, status="not_run", observer=kind) for name in names}
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("VK_LAYER_", "VK_ADD_LAYER_", "MTK_", "VK_INSTANCE_LAYERS", "PVRCARBON_"))
    }
    env.update(
        LP_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        VK_LAYER_PATH=str(args.out / kind),
        VK_INSTANCE_LAYERS=LAYER,
    )
    descriptor = hash_outputs and all(n.startswith(vk_output.RANDOM_PREFIX) for n in names)

    def hashes(tag, cases, data):
        if hash_outputs:
            vk_output.note_outputs(rows, cases, data, work, tag, descriptor)

    layout = None
    template2 = len(names) == 1 and template2_case(names[0])
    loader = None
    if bda_placement:
        if use_amber or not names or not all(n.startswith(BDA_PREFIX) for n in names):
            raise ValueError("BDA placement requires a dedicated BDA batch")
        env["MTK_CS_BDA_PLACEMENT"] = "1"
    if initialize_lvp:
        # The random descriptor tests invalidate entire allocations but only
        # write some words. Initialize at allocation time in ALL five processes.
        # Do not patch, discard or mask any recorded or replayed byte.
        if len(names) < 2 or not all(n.startswith("dEQP-VK.binding_model.descriptorset_random.") for n in names):
            raise ValueError("lavapipe initialization requires a random descriptor batch")
        env["LVP_POISON_MEMORY"] = "true"
        for row in rows.values():
            row["LVP_POISON_MEMORY"] = env["LVP_POISON_MEMORY"]
    if initialize_host:
        # Use one nonzero glibc allocation pattern for every subprocess,
        # including native dEQP. Hash the entire unmodified readback.
        env["MALLOC_PERTURB_"] = "42"
        for row in rows.values():
            row["MALLOC_PERTURB_"] = env["MALLOC_PERTURB_"]
        if disable_tcache:
            # glibc normally bypasses MALLOC_PERTURB_ for small allocations
            # served from the thread cache, including 256-byte X8_D24 uploads.
            tunable = "glibc.malloc.tcache_count=0"
            flags = [f for f in env.get("GLIBC_TUNABLES", "").split(":")
                     if f and not f.startswith("glibc.malloc.tcache_count=")]
            env["GLIBC_TUNABLES"] = ":".join([*flags, tunable])
            for row in rows.values():
                row["GLIBC_TUNABLES"] = tunable
    (work / "vulkan").symlink_to(args.data, target_is_directory=True)

    def invoke(tag, cmd, *, check_binary=False, **extra):
        nonlocal layout, loader
        log = work / (tag + ".log")
        if descriptor:
            extra["MTK_CS_DESCRIPTOR_COPIES"] = work / (tag + ".copies")
        with log.open("wb") as f:
            proc = subprocess.run(
                cmd,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                env={
                    **env,
                    "MTK_CS_READBACK": str(work / (tag + ".raw")),
                    **{k: str(v) for k, v in extra.items()},
                },
                timeout=args.timeout,
            )
        msg = log.read_text(errors="replace")
        errors = [line for line in msg.splitlines() if "PVRCarbon|ERROR:" in line]
        if proc.returncode or (errors and not (check_binary and set(errors) == {BINARY_DIAGNOSTIC})):
            detail = next(
                (
                    line
                    for line in msg.splitlines()
                    if "PVRCarbon|ERROR:" in line or "MTKCarbon:" in line
                ),
                msg[-160:],
            )
            failure = f"{tag} exit {proc.returncode} {detail[:240]}"
            if (template2 and tag == "pvrself" and LAYOUT_SELF_ERROR.fullmatch(failure)
                    and len(errors) == 4 and rows[names[0]]["pvr_to_mtk"].get("match") is True):
                # Only a completed playback of this vendor capture supplies a
                # trusted record boundary. Independently check the vendor export.
                replay_log = (work / "mtkplay.log").read_text()
                offsets = re.findall(r"^\d+ @(\d+) 040002b2$", replay_log, re.M)
                if len(offsets) != 1 or not re.search(r"MTKCarbon: replayed \d+ records, 0 presents", replay_log):
                    raise ValueError("missing push template replay")
                with calls.open("rb") as source:
                    source.seek(int(offsets[0]))
                    packet = source.read(76)
                exported = subprocess.run(
                    [args.pvr / "CLI/Linux_x86_64/PVRCarbonToTxt", "--export-arguments=0",
                     "-o=vendor-calls.txt", "pvr.pvrcbn"], cwd=work, env=env, timeout=args.timeout,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=True)
                loader = template_loader_evidence(failure, errors, msg, packet, exported.stdout,
                                                  (work / "vendor-calls.txt").read_text())
            else:
                check_play_diagnostic(tag, failure, errors, msg)
            if LAYOUT_PLAY_ERROR.fullmatch(failure) or LAYOUT_SELF_ERROR.fullmatch(failure):
                partial = work / (tag + ".raw")
                if partial.exists() and partial.stat().st_size:
                    raise ValueError(f"{tag} unexpected output before descriptor layout error")
            raise ValueError(failure)
        if bda_placement:
            actual = bda_layout(msg)
            if tag == "native":
                layout = actual
                for row in rows.values():
                    row["bda_placement"] = actual
            elif actual != layout:
                raise ValueError(f"{tag} BDA layout differs from native")
        return msg

    def vendor_play(tag, path, check_binary):
        text = invoke(
            tag, [args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen", path],
            check_binary=check_binary,
        )
        if "File loading has finished (0 errors" not in text or "PVRCarbon|Finished" not in text:
            raise ValueError("playback incomplete")
        return text.count(BINARY_DIAGNOSTIC)

    def live(tag, selected, **extra):
        roster = work / (tag + ".list")
        roster.write_text("\n".join(selected) + "\n")
        qpa = work / (tag + ".qpa")
        cmd = [
            args.deqp,
            "--deqp-caselist-file=" + str(roster),
            "--deqp-log-filename=" + str(qpa),
            "--deqp-log-images=disable",
        ]
        invoke(tag, cmd, MTK_CS_OFFSETS=work / (tag + ".idx"), **extra)
        return batch_status(qpa, selected)

    def fail(items, status, exc):
        for name in items:
            rows[name].update(status=status, error=str(exc)[:300])

    try:
        outcomes = live("native", names)
        for name, status in zip(names, outcomes, strict=True):
            rows[name].update(
                native=status,
                status={"Pass": "eligible", "NotSupported": "skip"}.get(status, "native_failure"),
            )
        counts, data = readbacks(work, "native", names)
        hashes("native", names, data)
        native = dict(zip(names, data, strict=True))
        for name, n in zip(names, counts, strict=True):
            if rows[name]["status"] != "eligible":
                continue
            if not n:
                rows[name]["status"] = "no_readback"
            else:
                rows[name].update(readbacks=n, native_sha256=sha256(native[name]).hexdigest())
    except Exception as exc:
        fail(names, "native_error", exc)
        return list(rows.values())
    selected = [n for n in names if rows[n]["status"] == "eligible"]
    if not selected:
        return list(rows.values())
    mode, = {memory_tracking(name) for name in selected}
    if mode != "compare":
        for name in selected:
            rows[name]["pvr_memory_tracking"] = mode

    def verify_mtk(trace, capture, nr, command):
        # Only a singleton can attribute this call and all output ranges to
        # one case. A successful self replay is never a cross-play match.
        name, = names
        row = rows[name]
        code, data = full_stream.prepare(trace, work)
        log = invoke("mtkself", [ROOT / "native/mtk-full", code, data, "--offscreen"], MTK_VERBOSE="1")
        _, (replay,) = readbacks(work, "mtkself", selected, nr)
        hashes("mtkself", selected, [replay])
        if (replay != capture or capture != native[name] or nr != [row["readbacks"]]
                or not vk_output.matching(row, "mtk") or not vk_output.matching(row, "mtkself")):
            raise ValueError("MTK capture or self replay differs from native")
        if not replayed_command(log, command):
            for key in ("range_sha256", "image_sha256"):
                row.get(key, {}).pop("mtkself", None)
            return False
        if command == "vkUpdateDescriptorSetWithTemplate":
            row["inline_template"] = True
        for key in ("range_sha256", "image_sha256"):
            for stage in ("pvr", "mtkplay"):
                row.get(key, {}).pop(stage, None)
        row.pop("pvr_to_mtk", None)
        row.update(status="mtk_only", vendor_unimplemented=command,
                   mtk_capture_sha256=sha256(capture).hexdigest(),
                   mtk_self=dict(match=True, batch_size=1, replay_sha256=sha256(replay).hexdigest()))
        return True

    check_binary = check_vendor_binary and all(".shader_object_binary." in n for n in selected)
    singleton = mtk_only and len(names) == 1
    expected = known_vendor_gap(names[0]) if singleton else None
    directions = [("pvr", "pvr_to_mtk"), ("mtk", "mtk_to_pvr")]
    if expected:
        directions.reverse()
    for tag, direction in directions:
        trace = work / (tag + ".pvrcbn")
        try:
            extra = (
                dict(
                    VK_LAYER_PATH=f"{args.pvr}/Recorder/Vk/Linux_x86_64:{args.out}/{kind}",
                    VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon:" + LAYER,
                    PVRCARBON_filename=trace,
                    PVRCARBON_frame_grab_enable="false",
                    PVRCARBON_align_recommended="false",
                    PVRCARBON_memory_tracking_mode=mode,
                )
                if tag == "pvr"
                else dict(
                    VK_LAYER_PATH=f"{ROOT}/native:{args.out}/{kind}",
                    VK_INSTANCE_LAYERS="VK_LAYER_MTK_full:" + LAYER,
                    MTK_FULL_LOG=work / "events",
                    # The 2026 R2 player accepts only its own feature
                    # placeholders for five newer vkCreateDevice nodes.
                    MTK_FULL_PVR_2026_R2="1",
                )
            )
            if tag == "pvr" and bda_placement:
                extra["PVRCARBON_page_guard_sync"] = "read_write"
            # use_after_copy uploads through staging buffers. A mapped
            # linear destination can still be changing at the next submit.
            if tag == "mtk" and all(name.startswith("dEQP-VK.api.copy_and_blit.core.use_after_copy.")
                                    for name in selected):
                extra["MTK_FULL_DEVICE_LINEAR_COPIES"] = "1"
                for name in selected:
                    rows[name]["mtk_device_linear_copies"] = True
            if live(tag, selected, **extra) != ["Pass"] * len(selected):
                raise ValueError("cases failed during recording")
            if tag == "mtk":
                full.write(trace, work / "events")
            nr, frames = readbacks(work, tag, selected)
            hashes(tag, selected, frames)
            if not all(nr):
                raise ValueError("missing capture output")
            if tag == "pvr":
                calls, external = full_stream.prepare(trace, work)
                # Only cases with native readback made it into this recording.
                playback = (["--deqp-batch", str(len(selected))]
                            if 2 <= len(selected) <= 1000 else ["--offscreen"])
                invoke("mtkplay", [ROOT / "native/mtk-full", calls, external, *playback],
                       **({"MTK_VERBOSE": "1"} if template2 else {}))
            else:
                if expected and verify_mtk(trace, frames[0], nr, expected):
                    return list(rows.values())
                try:
                    diagnostics = vendor_play("pvrplay", trace, check_binary)
                except ValueError as exc:
                    # A new singleton may encounter a known unsupported API.
                    # Require the exact vendor diagnostic and a successful
                    # first direction before accepting the MTK-only result.
                    if singleton:
                        command = ("vkGetMemoryFdKHR" if FD_PLAY_ERROR.fullmatch(str(exc)) else
                                   "vkGetDescriptorSetLayoutSizeEXT" if LAYOUT_PLAY_ERROR.fullmatch(str(exc))
                                   else None)
                        partial = work / "pvrplay.raw"
                        if (command and not expected and rows[names[0]]["pvr_to_mtk"]["match"]
                                and (not partial.exists() or not partial.stat().st_size)
                                and verify_mtk(trace, frames[0], nr, command)):
                            return list(rows.values())
                        raise
                    # A missing vendor command must never turn into a pass.
                    # Compare with the vendor's own capture of this same case.
                    stage = descriptor_shader_stage(selected[0])
                    layout_case = descriptor_layout_readback(selected[0]) or stage
                    if len(names) == 1 and (
                        (selected[0] in FD_CASES and FD_PLAY_ERROR.fullmatch(str(exc)))
                        or (layout_case and LAYOUT_PLAY_ERROR.fullmatch(str(exc)))
                    ):
                        row = rows[selected[0]]
                        row[direction] = dict(match=False, error=str(exc),
                                              capture_sha256=sha256(frames[0]).hexdigest())
                        try:
                            vendor_play("pvrself", work / "pvr.pvrcbn", False)
                        except ValueError as control:
                            row["vendor_self"] = dict(error=str(control), batch_size=1, match=False)
                            if loader:
                                row["vendor_self"]["loader"] = loader
                        if layout_case:
                            if stage:
                                row["descriptor_checks"] = {
                                    key: multiple_shader_checks((work / (key + ".qpa")).read_text(), stage,
                                                                program=fixed_descriptor_program(selected[0]))
                                    for key in ("native", "pvr", "mtk")
                                }
                            # The vendor aborts before executing the shader. Verify
                            # the entire MTK recording independently, preserving
                            # the failed cross direction and both diagnostics.
                            calls, external = full_stream.prepare(trace, work)
                            invoke("mtkself", [ROOT / "native/mtk-full", calls, external, "--offscreen"])
                            _, self_output = readbacks(work, "mtkself", selected, nr)
                            row["mtk_self"] = dict(
                                match=self_output[0] == frames[0] == native[selected[0]],
                                replay_sha256=sha256(self_output[0]).hexdigest(),
                                batch_size=1,
                            )
                        continue
                    raise
                if diagnostics:
                    # PVRCarbon 2026 R2 tries to parse Mesa's opaque BINARY_EXT
                    # as SPIR-V. Require the same diagnostic on the vendor's
                    # own recording and an independent bit-exact self replay.
                    count = vendor_play("pvrself", work / "pvr.pvrcbn", check_binary)
                    if count != diagnostics:
                        raise ValueError(f"vendor binary diagnostics differ ({diagnostics}/{count})")
                    _, control = readbacks(work, "pvrself", selected, nr)
                    for name, data in zip(selected, control, strict=True):
                        rows[name]["vendor_self"] = dict(
                            diagnostic=BINARY_DIAGNOSTIC,
                            batch_diagnostics=count,
                            batch_size=len(selected),
                            replay_sha256=sha256(data).hexdigest(),
                            match=data == native[name],
                        )
                    if any(not rows[n]["vendor_self"]["match"] for n in selected):
                        raise ValueError("vendor binary self replay mismatch")
            playing = "mtkplay" if tag == "pvr" else "pvrplay"
            _, actual = readbacks(work, playing, selected, nr)
            hashes(playing, selected, actual)
            for name, a, b in zip(selected, frames, actual, strict=True):
                rows[name][direction] = dict(
                    match=(a == b == native[name] and vk_output.matching(rows[name], tag)
                           and vk_output.matching(rows[name], playing)),
                    capture_sha256=sha256(a).hexdigest(),
                    replay_sha256=sha256(b).hexdigest(),
                )
        except Exception as exc:
            if expected and tag == "mtk":
                fail(selected, "cross_error", exc)
                return list(rows.values())
            for name in selected:
                rows[name][direction] = dict(match=False, error=str(exc)[:300])
    for name in selected:
        row = rows[name]
        row["status"] = (
            "pass" if all(row[k]["match"] for k in ("mtk_to_pvr", "pvr_to_mtk")) else "failed"
        )
    return list(rows.values())


def family(args, group):
    dest = args.out / group
    dest.mkdir(exist_ok=True)
    with gzip.open(args.index / (group + ".gz"), "rt") as f:
        names = (x.strip() for x in itertools.islice(f, args.limit or None))
        if args.cases:
            wanted = args.wanted[group]
            selection = [name for name in names if name in wanted]
            if set(selection) != wanted:
                raise ValueError("case missing in current catalogue")
            names = iter(selection)
        start = 0
        while selected := list(itertools.islice(names, 1 if group in args.isolate else args.batch)):
            if shutil.disk_usage(args.out).free < 512 << 20:
                raise OSError("less than 512 MiB available")
            report = dest / (str(start) + ".json")
            if report.exists() and not args.retry:
                data = json.loads(report.read_text())
                if [r["case"] for r in data] != selected:
                    raise ValueError("selection changed, use new directory")
            else:
                # Keep the original report boundaries when a batch spans modes.
                data = []
                for _, names_in_mode in itertools.groupby(selected, memory_tracking):
                    with TemporaryDirectory(dir=dest) as t:
                        part = probe(args, Path(t), list(names_in_mode))
                        if args.keep and any(row["status"] == "failed" for row in part):
                            failure = dest / ("failure-" + str(start + len(data)))
                            shutil.copytree(t, failure, symlinks=True)
                        data.extend(part)
                pending = report.with_suffix(".tmp")
                pending.write_text(json.dumps(data, indent=2) + "\n")
                pending.replace(report)
            print(group, start, dict(Counter(x["status"] for x in data)), flush=True)
            start += len(selected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["index", "run", "report"])
    parser.add_argument("index", type=Path)
    parser.add_argument("--listing", type=Path)
    parser.add_argument("--deqp", type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--pvr", type=Path, default=os.getenv("PVR"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0, help="maximum cases per family (0 for all)")
    parser.add_argument("--batch", type=int, default=1000)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--group", nargs="+")
    parser.add_argument("--cases", type=Path, help="additional cases in original catalogue order")
    parser.add_argument(
        "--isolate", nargs="+", default=[], help="families to execute one case per process"
    )
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args()
    if args.stage == "index":
        return catalogue(args.listing, args.index)
    counts = json.loads((args.index / "counts.json").read_text())
    if args.group and any(n not in counts for n in args.group):
        parser.error("unknown group")
    args.out = args.out.resolve()
    if args.batch < 1 or args.limit < 0 or args.timeout < 1:
        parser.error("invalid batch size, limit or timeout")
    if args.cases:
        roster = args.cases.read_text().splitlines()
        if not roster or len(set(roster)) != len(roster):
            parser.error("empty or duplicate cases")
        args.wanted = {}
        for name in roster:
            parts = name.split(".", 2)
            if len(parts) != 3 or not name.startswith(ORIGIN) or parts[1] not in counts:
                parser.error("bad case")
            args.wanted.setdefault(parts[1], set()).add(name)
        args.group = list(args.wanted)
    if args.stage == "run":
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        for k in ("deqp", "data", "pvr"):
            setattr(args, k, getattr(args, k).resolve())
        if not all((args.data.is_dir(), args.deqp.is_file(), args.pvr.is_dir())):
            parser.error("missing environment")
        for kind, extra in [("observer", []), ("amber", ["-DMTK_CS_AMBER"])]:
            obs = args.out / kind
            obs.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(OB / "observe.json", obs / "observe.json")
            subprocess.run(
                [
                    "g++",
                    "-std=c++17",
                    "-shared",
                    "-fPIC",
                    "-Wl,-Bsymbolic",
                    *extra,
                    OB / "observe.cpp",
                    "-o",
                    obs / "libcscheck.so",
                ],
                check=True,
            )
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            list(pool.map(lambda g: family(args, g), args.group or counts))
    rows = []
    for group, total in counts.items():
        results = []
        for path in sorted((args.out / group).glob("*.json")):
            results.extend(json.loads(path.read_text()))
        status = Counter(r["status"] for r in results)
        rows.append(
            dict(
                group=group,
                total=total,
                attempted=len(results),
                remaining=total - len(results),
                status=dict(status),
                results=results,
            )
        )
    (args.out / "vk-groups.json").write_text(json.dumps(rows, indent=2) + "\n")
    print(len(rows), "families", sum(counts.values()), "tests")
    return int(any(set(r["status"]) - {"pass", "skip"} for r in rows))


if __name__ == "__main__":
    sys.exit(main())
