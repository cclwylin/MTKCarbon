"""Emit a single Vulkan frame. Only trusted traces are supported.

The native decoder validates the frame on the GPU and supplies exact packet
boundaries. The exported program owns the call order. Its binary assets contain
argument blocks and uploads, without a command stream or original capture.
"""

import hashlib
import json
import math
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

import benchmark_stream
import full
import full_stream

ROOT = Path(__file__).resolve().parent
NATIVE = ROOT / "native"
TEMPLATES = ROOT / "cpp_templates"
RECORD = re.compile(rb"(\d+) @(\d+) ([\da-fA-F]{8})")
FIXED = {
    "vkCmdDraw": "4I",
    "vkCmdDrawIndexed": "IIIiI",
    "vkCmdDispatch": "3I",
    "vkCmdDispatchBase": "6I",
    "vkCmdEndRenderPass": "",
    "vkCmdSetLineWidth": "f",
    "vkCmdSetDepthBias": "3f",
    "vkCmdEndRendering": "",
}


class NeedsTrim(ValueError):
    """The input may require frame selection before it can be exported."""


def _index(lines, code, presents=1):
    """Use exact replay offsets, never opcode candidates inside payloads."""
    rows = []
    reported = None
    for line in lines:
        summary = re.fullmatch(rb"MTKCarbon: replayed (\d+) records, (\d+) presents", line.rstrip())
        if summary:
            if reported is not None or int(summary[2]) != presents:
                raise ValueError("unexpected native presentation count")
            reported = int(summary[1])
            continue
        match = RECORD.fullmatch(line.rstrip())
        if not match:
            continue
        number, offset, op = match.groups()
        start, opcode = int(offset), int(op, 16)
        if (int(number) != len(rows) or start < 20 or start + 4 > len(code)
                or (not rows and start != 20) or (rows and start < rows[-1][0] + 4)
                or struct.unpack_from("<I", code, start)[0] != opcode):
            raise ValueError("invalid native call boundaries")
        rows.append((start, opcode))
    if not rows:
        raise ValueError("native replay did not report any commands")
    if reported != len(rows):
        raise ValueError("incomplete native call log")
    return rows


def _handle(t, key):
    return f"handle<Vk{t}>(s, {key:#x}ULL)"


def _literal(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("nonfinite Vulkan argument")
        return f"{value!r}f"
    return str(value)


def _simple(name, payload):
    """Materialize editable core draw, dispatch and dynamic state operations."""
    if len(payload) < 8 or not name.startswith("vkCmd"):
        return
    cmd = _handle("CommandBuffer", struct.unpack_from("<Q", payload)[0])
    if name == "vkCmdTraceRaysKHR" and len(payload) == 148:
        import cpp_ray

        return cpp_ray.dispatch(payload)
    if name in FIXED and len(payload) == 8 + struct.calcsize("<" + FIXED[name]):
        values = struct.unpack_from("<" + FIXED[name], payload, 8)
        if all(math.isfinite(x) for x in values):
            return f"{name}({', '.join([cmd, *map(_literal, values)])});"
    if name in ("vkCmdDrawIndexedIndirect", "vkCmdDrawIndirect") and len(payload) == 32:
        buf, offset, count, stride = struct.unpack_from("<QQII", payload, 8)
        return f"{name}({cmd}, {_handle('Buffer', buf)}, {offset}ULL, {count}, {stride});"
    if name == "vkCmdDispatchIndirect" and len(payload) == 24:
        buf, offset = struct.unpack_from("<QQ", payload, 8)
        return f"{name}({cmd}, {_handle('Buffer', buf)}, {offset}ULL);"
    if name == "vkCmdPushConstants" and len(payload) >= 44:
        layout, flags, offset, size, ptr, n = struct.unpack_from("<QIIIQQ", payload, 8)
        if ptr and 0 < n == size <= 256 and size % 4 == 0 and len(payload) == 44 + size:
            words = ", ".join(f"{v:#010x}u" for v, in struct.iter_unpack("<I", payload[44:]))
            return (f"{{ uint32_t words[] = {{{words}}};\n"
                    f"  patchAddresses(s, words, sizeof(words));\n"
                    f"  vkCmdPushConstants({cmd}, {_handle('PipelineLayout', layout)}, "
                    f"{flags}u, {offset}, sizeof(words), words); }}")
    if name == "vkCmdBindVertexBuffers" and len(payload) >= 64:
        first, count, ptr, n = struct.unpack_from("<IIQQ", payload, 8)
        if ptr and 0 < n == count <= 32 and len(payload) == 48 + n * 16:
            pos = 32 + n * 8
            ptr, length = struct.unpack_from("<QQ", payload, pos)
            if ptr and length == n:
                buffers = ", ".join(_handle("Buffer", v) for v, in struct.iter_unpack("<Q", payload[32:pos]))
                offsets = ", ".join(f"{v}ULL" for v, in struct.iter_unpack("<Q", payload[pos + 16:]))
                return (f"{{ const VkBuffer buffers[] = {{{buffers}}};\n"
                        f"  const VkDeviceSize offsets[] = {{{offsets}}};\n"
                        f"  vkCmdBindVertexBuffers({cmd}, {first}, {count}, buffers, offsets); }}")
    if name == "vkCmdBindPipeline" and len(payload) == 20:
        point, pipeline = struct.unpack_from("<IQ", payload, 8)
        return f"{name}({cmd}, VkPipelineBindPoint({point}), {_handle('Pipeline', pipeline)});"
    if name == "vkCmdBindIndexBuffer" and len(payload) == 28:
        buf, offset, kind = struct.unpack_from("<QQI", payload, 8)
        return f"{name}({cmd}, {_handle('Buffer', buf)}, {offset}ULL, VkIndexType({kind}));"
    if name in ("vkCmdSetViewport", "vkCmdSetScissor") and len(payload) >= 32:
        first, count, ptr, n = struct.unpack_from("<IIQQ", payload, 8)
        viewport = name == "vkCmdSetViewport"
        fmt = "<6f" if viewport else "<iiII"
        if ptr and 0 < n == count <= 32 and len(payload) == 32 + n * struct.calcsize(fmt):
            rows = list(struct.iter_unpack(fmt, payload[32:]))
            if not all(math.isfinite(v) for row in rows for v in row):
                return
            if viewport:
                items = ["{" + ", ".join(map(_literal, row)) + "}" for row in rows]
            else:
                items = [f"{{{{{x}, {y}}}, {{{w}u, {h}u}}}}" for x, y, w, h in rows]
            kind = "VkViewport" if viewport else "VkRect2D"
            return (f"{{ const {kind} values[] = {{{', '.join(items)}}};\n"
                    f"  {name}({cmd}, {first}, {count}, values); }}")
    if name == "vkCmdBeginRenderPass" and len(payload) >= 84:
        ptr, tag, chain, renderpass, fb, x, y, w, h, count, colors, n = struct.unpack_from(
            "<QIQQQiiIIIQQ", payload, 8)
        if ptr and tag == 43 and not chain and colors and 0 < n == count <= 32 and len(payload) == 84 + n * 16:
            clears = list(struct.iter_unpack("<4f", payload[80:-4]))
            if not all(math.isfinite(v) for color in clears for v in color):
                return
            values = ",\n      ".join("clearValue(" + ", ".join(map(_literal, c)) + ")" for c in clears)
            contents, = struct.unpack_from("<I", payload, len(payload) - 4)
            return (f"{{ const VkClearValue clears[] = {{\n      {values}\n  }};\n"
                    "  VkRenderPassBeginInfo info{};\n"
                    "  info.sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO;\n"
                    f"  info.renderPass = {_handle('RenderPass', renderpass)};\n"
                    f"  info.framebuffer = {_handle('Framebuffer', fb)};\n"
                    f"  info.renderArea = {{{{{x}, {y}}}, {{{w}u, {h}u}}}};\n"
                    f"  info.clearValueCount = {count};\n  info.pClearValues = clears;\n"
                    f"  vkCmdBeginRenderPass({cmd}, &info, VkSubpassContents({contents})); }}")


def _shader(payload, out, index):
    if len(payload) < 84:
        return
    device, ptr, tag, chain, flags, size, code, n = struct.unpack_from("<QQIQIQQQ", payload)
    if not (ptr and tag == 16 and not chain and code and 20 <= size == 4 * n
            and len(payload) == 84 + size and payload[56:60] == b"\x03\x02\x23\x07"):
        return
    allocator, result_ptr, status, token = struct.unpack_from("<QQiQ", payload, 56 + size)
    if allocator or not result_ptr or status or not token:
        return
    path = f"shader_{index:04d}.spv"
    (out / path).write_bytes(payload[56:56 + size])
    return f'shader(s, {_handle("Device", device)}, {token:#x}ULL, {flags}u, "{path}");'


def _ranges(trace, rows, names, headless, staging):
    """Translate inclusive trim UIDs to half-open native replay record ranges."""
    from cpp_export import sidecar

    ops = [names.get(str(op), "") for _, op in rows]
    meta = sidecar(trace)
    ray_bounds = None
    if staging and "vkCmdTraceRaysKHR" in ops:
        import ray_stream

        # A later Helios frame starts with a TLAS update, before the
        # render command pool reset. Keep that update inside the loop.
        stream = ray_stream.Stream(trace, allow_single=True)
        if len(stream.bounds) != 2:
            raise NeedsTrim("expected one Helios launch")
        ray_bounds = tuple(uid - stream.device for uid in stream.bounds)
    if meta:
        regions = meta["regions"]
        frame = regions["frame_roi"]
        end = regions["teardown"]["last_uid"] + 1
        prefix = end - len(rows)
        lo, hi = frame["first_uid"] - prefix, frame["last_uid"] + 1 - prefix
        if (prefix < 1 or not 0 < lo < hi <= len(rows)
                or frame["record_count"] != hi - lo
                or regions["init"]["last_uid"] + 1 != frame["first_uid"]
                or regions["teardown"]["first_uid"] != frame["last_uid"] + 1
                or ops[hi - 1] != ("vkQueueWaitIdle" if staging else "vkQueuePresentKHR")):
            raise ValueError("invalid Vulkan frame region")
        if ray_bounds is not None and (lo, hi) != ray_bounds:
            raise ValueError("Helios trim sidecar does not match the complete frame region")
        return lo, hi
    if headless:
        # Recreate the temporary copy image each iteration.
        return max(i for i, n in enumerate(ops) if n == "vkBeginCommandBuffer"
                   and i < ops.index("vkCmdDrawIndexed")), ops.index("vkQueueWaitIdle") + 1
    if staging:
        # A validated single launch can also be used without its trim sidecar.
        if ray_bounds is not None:
            return ray_bounds
        hi = len(ops) - ops[::-1].index("vkQueueWaitIdle")
        return max(i for i, (_, op) in enumerate(rows[:hi]) if op == 0x04020003), hi
    hi = ops.index("vkQueuePresentKHR") + 1
    # Many apps pre-record command buffers before entering the frame loop.
    acquire = [i for i, n in enumerate(ops[:hi]) if n in ("vkAcquireNextImageKHR", "vkAcquireNextImage2KHR")]
    if len(acquire) != 1:
        raise ValueError("expected one swapchain acquire or a valid trim sidecar")
    lo = acquire[0]
    while lo and ops[lo - 1] in ("vkWaitForFences", "vkResetFences"):
        lo -= 1
    return lo, hi


def _checkpoint(code, rows, names, lo):
    """Locate the self-contained upload emitted by snapshot_state.History."""
    from snapshot_state import MAPPING, MEMORY, STAGING

    for i, (pos, op) in enumerate(rows[:lo]):
        if op != 0x04020003 or struct.unpack_from("<Q", code, pos + 4)[0] != MAPPING:
            continue
        start = i - 6  # idle, buffer+requirements+memory+bind, map, write
        if (start < 0 or names.get(str(rows[start][1])) != "vkQueueWaitIdle"
                or struct.unpack_from("<Q", code, rows[start + 2][0] + 12)[0] != STAGING):
            raise ValueError("invalid checkpoint staging sequence")
        for end in range(i + 1, lo):
            offset, op = rows[end]
            if names.get(str(op)) == "vkFreeMemory":
                if struct.unpack_from("<Q", code, offset + 12)[0] == MEMORY:
                    return range(start, end + 1)
                break
        raise ValueError("incomplete checkpoint staging sequence")
    return range(0)


def _timeline_setup(code, rows, names, lo, hi):
    """Recognize a zero-based timeline driving an in-place compute update.

    Keep the live destination buffer and descriptors. Only the transient
    staging upload, copy and synchronization are replayed on later iterations.
    """
    ops = [names.get(str(op), "") for _, op in rows]
    if "vkCmdDispatch" not in ops[lo:hi] or not any(
            n in ("vkWaitSemaphores", "vkWaitSemaphoresKHR") for n in ops[lo:hi]):
        return None, ()

    def payload(i):
        return code[rows[i][0] + 4:rows[i + 1][0]]

    waits = [payload(i) for i in range(lo, hi) if ops[i] in ("vkWaitSemaphores", "vkWaitSemaphoresKHR")]
    if (len(waits) != 1 or len(waits[0]) != 96 or struct.unpack_from("<I", waits[0], 32)[0] != 1
            or struct.unpack_from("<Q", waits[0], 76)[0] != 0):
        return None, ()
    token = struct.unpack_from("<Q", waits[0], 52)[0]
    creates = []
    for i in range(lo):
        if ops[i] == "vkCreateSemaphore":
            data = payload(i)
            if (len(data) == 84 and struct.unpack_from("<IQIQ", data, 28) == (1000207002, 0, 1, 0)
                    and struct.unpack_from("<Q", data, 76)[0] == token):
                creates.append(i)
    if len(creates) != 1:
        return None, ()
    # Only standalone copies from a transient, externally uploaded source.
    pattern = ("vkCreateBuffer", "", "", "vkAllocateMemory", "vkMapMemory", "",
               "vkUnmapMemory", "vkBindBufferMemory", "vkCreateBuffer", "", "",
               "vkAllocateMemory", "vkBindBufferMemory", "vkAllocateCommandBuffers",
               "vkBeginCommandBuffer", "vkCmdCopyBuffer", "vkEndCommandBuffer",
               "vkCreateFence", "vkQueueSubmit", "vkWaitForFences", "vkDestroyFence",
               "vkFreeCommandBuffers", "vkDestroyBuffer", "vkFreeMemory")
    for start in range(lo - len(pattern) + 1):
        if ops[start] != "vkCreateBuffer" or any(
                name and ops[start+j] != name for j, name in enumerate(pattern)):
            continue
        if rows[start+5][1] != 0x04020003:
            continue
        copy = payload(start+15)
        if len(copy) != 68:
            continue
        src, dst, count = struct.unpack_from("<QQI", copy, 8)
        src_offset, dst_offset, size = struct.unpack_from("<QQQ", copy, 44)
        target = payload(start+8)
        if (count != 1 or src_offset or dst_offset or len(target) != 96
                or struct.unpack_from("<Q", target, 32)[0] != size
                or not struct.unpack_from("<I", target, 40)[0] & 0x20
                or struct.unpack_from("<Q", payload(start+7), 8)[0] != src
                or struct.unpack_from("<Q", payload(start+12), 8)[0] != dst
                or struct.unpack_from("<Q", payload(start+22), 8)[0] != src):
            continue
        return creates[0], (*range(start, start+8), *range(start+13, start+len(pattern)))
    return None, ()


def _semaphores(code, rows, names, lo, hi):
    """Restore the binary semaphore hand-off between setup compute and graphics.

    A pre-acquire compute pass can feed the draw once, then wait for the draw's
    completion before simulating the *next* frame. Repeat the fixed draw, not
    another simulation step. Only handle a matched binary pair on one queue.
    """
    import snapshot_vk

    class Submissions(snapshot_vk.Decoder):
        def _prefix(self):
            pass  # Native record boundaries are already known.

    def args(i):
        pos, _ = rows[i]
        end = rows[i + 1][0] if i + 1 < len(rows) else len(code)
        decoder = Submissions(code[pos:end])
        _, _, result, _ = next(decoder.calls())
        if decoder.pos != end - pos:
            raise ValueError("unexpected submission layout")
        return result

    if not lo or names.get(str(rows[hi - 1][1])) != "vkQueuePresentKHR":
        return []
    incoming, outgoing, queues = set(), set(), set()
    try:
        for i in range(lo, hi):
            pos, op = rows[i]
            name = names.get(str(op))
            if name == "vkAcquireNextImageKHR":
                outgoing.add(struct.unpack_from("<Q", code, pos + 28)[0])
            if name == "vkQueueSubmit":
                submit = args(i)
                queues.add(submit["queue"])
                for batch in submit["pSubmits"] or ():
                    if batch["pNext"]:
                        return []
                    waits = set(batch["pWaitSemaphores"] or ())
                    incoming |= waits - outgoing
                    outgoing -= waits
                    outgoing.update(batch["pSignalSemaphores"] or ())
        if not incoming or len(queues) != 1:
            return []
        queue = queues.pop()
        outgoing -= set(args(hi - 1)["pPresentInfo"]["pWaitSemaphores"] or ())
        outgoing.discard(0)
        # Require the missing signal to be produced by the final setup submit.
        previous = next(i for i in reversed(range(lo)) if names.get(str(rows[i][1])) == "vkQueueSubmit")
        batches = args(previous)["pSubmits"]
        if not batches or len(batches) != 1 or batches[0]["pNext"]:
            return []
        if (len(incoming) != 1 or len(outgoing) != 1
                or incoming != set(batches[0]["pSignalSemaphores"] or ())):
            return []
    except (ValueError, StopIteration, KeyError):
        return []  # No inferred hand-off for an unsupported submission layout.
    return [f"restoreHandoff(s, {_handle('Queue', queue)}, {_handle('Semaphore', outgoing.pop())}, "
            f"{_handle('Semaphore', incoming.pop())});"]


def _fences(code, rows, names, lo, hi):
    """Recover entry conditions of single-queue fences retained across ROIs.

    Each fence handed to a submit must be unsignalled. A successful infinite
    wait before any submit instead relies on completion of an earlier frame.
    Fences created inside the loop already get their recorded initial state.
    """
    required, local, queues = {}, set(), set()
    for i in range(lo, hi):
        pos, op = rows[i]
        name = names.get(str(op))
        if name not in ("vkQueueSubmit", "vkWaitForFences", "vkResetFences",
                        "vkAcquireNextImageKHR", "vkCreateFence", "vkDestroyFence"):
            continue
        stop = rows[i + 1][0] if i + 1 < len(rows) else len(code)
        payload = code[pos + 4:stop]
        token = lambda offset: struct.unpack_from("<Q", payload, offset)[0]
        if name == "vkQueueSubmit":
            queues.add(token(0))
            if token(-12):
                required.setdefault(token(-12), False)
        elif name == "vkAcquireNextImageKHR":
            if token(32):
                required.setdefault(token(32), False)
        elif name in ("vkCreateFence", "vkDestroyFence"):
            local.add(token(-8) if name == "vkCreateFence" else token(8))
        elif struct.unpack_from("<I", payload, 8)[0] == 1 and token(20) == 1:
            if name == "vkResetFences":
                required.setdefault(token(28), None)
            elif token(40) == (1 << 64) - 1 and payload[-4:] == bytes(4):
                required.setdefault(token(28), True)
    if len(queues) != 1:
        return []
    queue = queues.pop()
    return [f"restoreFence(s, {_handle('Queue', queue)}, {_handle('Fence', fence)}, {str(need).lower()});"
            for fence, need in required.items() if fence not in local and need is not None]


def _emit(out, code, rows, names, bounds=None):
    lo, hi = bounds or (0, len(rows))
    shaders = draws = dispatches = 0
    labels = {v: k for k, v in json.loads((NATIVE / "opcodes.json").read_text()).items()}
    labels[0x04020003] = "mapped memory update"
    early_acquire = None
    checkpoint = _checkpoint(code, rows, names, lo)
    timeline, upload = _timeline_setup(code, rows, names, lo, hi)
    reset_timeline = []
    if upload:
        if checkpoint:
            raise ValueError("multiple independent GPU checkpoints")
        checkpoint = upload
    restore_commands = []
    with (out / "parameters.bin").open("wb") as params, (out / "init.cpp").open("w") as setup, \
            (out / "roi.cpp").open("w") as frame:
        params.write(code[:20])
        for source in (setup, frame):
            source.write("""// Arguments of complex commands are addressed by byte offset in parameters.bin.
// The typed helpers are defined in commands.cpp. See main.cpp for the loop.
#include "commands.hpp"
#include "project.hpp"

""")
        for phase, source, begin, end in (("init", setup, 0, lo), ("roi", frame, lo, hi),
                                          ("teardown", setup, hi, len(rows))):
            groups = []
            for start in range(begin, end, 512):
                group = f"{phase}_{len(groups)}"
                groups.append(group)
                source.write(f"static void {group}(Stream& s) {{\n")
                for i in range(start, min(start + 512, end)):
                    pos, op = rows[i]
                    stop = rows[i + 1][0] if i + 1 < len(rows) else len(code)
                    name = names.get(str(op), "")
                    payload = code[pos + 4:stop]
                    text = _simple(name, payload)
                    if name == "vkCreateShaderModule":
                        text = _shader(payload, out, shaders)
                        shaders += int(text is not None)
                    if not text:
                        args = f"parameters(s, {params.tell()})"
                        params.write(payload)
                        if name:
                            text = f"captured::{name}({args});"
                        else:
                            label = labels.get(op, "internal")
                            text = f"captured::auxiliary({args}, {op:#x});  // {label}"
                    if name == "vkAcquireNextImageKHR" and phase == "init":
                        early_acquire = text
                    if name.startswith("vkCmdDraw"):
                        source.write(f"    // Draw {draws}\n")
                        draws += 1
                    if name.startswith("vkCmdDispatch"):
                        dispatches += 1
                    if i == timeline:
                        device = _handle("Device", struct.unpack_from("<Q", payload)[0])
                        sem = _handle("Semaphore", struct.unpack_from("<Q", payload, 76)[0])
                        reset_timeline = [f"vkDestroySemaphore({device}, {sem}, nullptr);", text]
                    if i in checkpoint:
                        if i == checkpoint[0]:
                            source.write("    markCheckpoint(s);\n")
                        restore_commands.append(text)
                    source.write("    " + text.replace("\n", "\n    ") + "\n")
                source.write("}\n\n")
            if phase == "roi" and restore_commands:
                source.write("// Restore only the carried GPU resources before repeating the same frame.\n")
                source.write("static void restoreHistory(Stream& s) {\n    seekCheckpoint(s);\n")
                for text in restore_commands:
                    source.write("    " + text.replace("\n", "\n    ") + "\n")
                source.write("    seekFrame(s);\n}\n\n")
            source.write(f"void {phase}() {{\n")
            if phase == "init":
                source.write("    Stream& s = createState();\n")
            elif phase == "roi":
                source.write("    Stream& s = beginFrame();\n")
                if reset_timeline:
                    source.write("    // Timeline counters only increase. Start a new one after device idle.\n")
                    for text in reset_timeline:
                        source.write(f"    if (repeating()) {text}\n")
                if restore_commands:
                    source.write("    if (repeating()) restoreHistory(s);\n")
                for restore in _semaphores(code, rows, names, lo, hi):
                    source.write(f"    if (repeating()) {restore}\n")
                for restore in _fences(code, rows, names, lo, hi):
                    source.write(f"    if (repeating()) {restore}\n")
                if early_acquire:
                    source.write("    // First acquire ran during swapchain setup. Signal again on reuse.\n")
                    source.write(f"    if (repeating()) {early_acquire}\n")
            else:
                source.write("    Stream& s = finishFrames();\n")
            for group in groups:
                source.write(f"    {group}(s);\n")
            if phase == "roi":
                source.write("    readFrame();\n")
            if phase == "teardown":
                source.write("    destroyState();\n")
            source.write("}\n\n")
    (out / "project.hpp").write_text("#pragma once\nvoid init();\nvoid roi();\nvoid teardown();\n")
    return dict(commands=len(rows), draws=draws, dispatches=dispatches, shaders=shaders,
                init_commands=lo, roi_commands=hi - lo, teardown_commands=len(rows) - hi)


def export(trace, out, timeout, *, headless=False, buffer_size=None, ordinal=1, prevalidated=None):
    """Export one presented frame, linear image or known staging readback.

    prevalidated is for the Helios batch adapter only. It uses exact boundaries
    parsed from a trim that just passed the native readback comparison.
    """
    staging = buffer_size is not None
    if staging and (headless or buffer_size not in (1920 * 1080 * 4, benchmark_stream.HELIOS_HD_BYTES)):
        raise ValueError("expected a supported offscreen buffer")
    if prevalidated is not None and buffer_size != benchmark_stream.HELIOS_HD_BYTES:
        raise ValueError("prevalidated input requires Helios")
    registry = Path(os.getenv("VK_XML") or Path(os.getenv("VULKAN_SDK", "/usr")) / "share/vulkan/registry/vk.xml")
    if not registry.is_file():
        raise ValueError("set VK_XML to the Vulkan registry matching your Vulkan headers")
    observer = ROOT / "tests/headless_observer" if headless else full.RGBA
    if staging:
        observer = benchmark_stream.OBSERVER
    manifest = "check.json" if headless or staging else "VkLayer_mtk_rgba.json"
    layer = json.loads((observer / manifest).read_text())
    library = layer["layer"]["library_path"]
    if not (NATIVE / "mtk-full").is_file() or not (observer / library).is_file():
        raise ValueError("build the Vulkan replay and readback layer with make all before export")
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        tmp = Path(scratch)
        calls, data = full_stream.prepare(trace, tmp)
        raw, shape = tmp / "reference.rgba", tmp / "extent"
        cmd = [NATIVE / "mtk-full", calls, data]
        env = dict(os.environ, VK_LAYER_PATH=str(observer), VK_INSTANCE_LAYERS=layer["layer"]["name"],
                   MTK_RGBA_FRAMES="1", MTK_RGBA_LAST_ONLY="0", MTK_RGBA_EXTENT=str(shape),
                   MTK_RGBA=str(raw), MTK_VERBOSE="1")
        if headless or staging:
            cmd.append("--offscreen")
        if staging:
            env = benchmark_stream.observe(env, raw, buffer_size, ordinal)
        elif headless:
            env["MTK_RENDER_RAW"] = str(raw)
        with (tmp / "records").open("w+b") as log:
            if prevalidated is not None:
                rows, raw = prevalidated
            else:
                replay = subprocess.run(cmd, env=env, stderr=log, timeout=timeout)
                if replay.returncode:
                    log.seek(max(0, log.tell() - 320))
                    detail = log.read().decode(errors="replace").strip()
                    if not headless and "incomplete stream" in detail:
                        raise NeedsTrim("expected one Vulkan present. Use trim for multi-frame captures. " + detail)
                    raise ValueError("failed to replay the Vulkan frame. " + detail)
            if staging:
                width, height = 1920, 1080
                if not raw.is_file() or raw.stat().st_size != buffer_size:
                    raise ValueError("missing or incomplete offscreen readback")
            elif headless:
                width = height = 1024
                if not raw.is_file() or raw.stat().st_size != width * height * 4:
                    raise ValueError("expected one 1024x1024 RGBA8 readback")
            else:
                width, height = full.extent(raw, shape, 1)
            with (out / "commands.cpp").open("wb") as implementation:
                subprocess.run([sys.executable, NATIVE / "gen_player.py", registry, "--frame-api",
                                tmp / "api.json"], stdout=implementation, check=True, timeout=timeout)
            names = json.loads((tmp / "api.json").read_text())
            template = (TEMPLATES / "commands.hpp.in").read_text()
            declarations = "\n".join(f"void {name}(Stream&);" for name in names.values())
            template = template.replace("@HEADLESS@", "true" if headless else "false")
            template = template.replace("@STAGING@", str(buffer_size or 0)).replace("@ORDINAL@", str(int(ordinal)))
            (out / "commands.hpp").write_text(template.replace("@DECLARATIONS@", declarations))
            log.seek(0)
            with calls.open("rb") as fp, mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ) as code:
                presents = 0 if headless or staging else 1
                if prevalidated is None:
                    rows = _index(log, code, presents)
                if any(op == 0x04000000 for _, op in rows):
                    raise ValueError("additional Vulkan instances are unsupported")
                if sum(names.get(str(op)) == "vkQueuePresentKHR" for _, op in rows) != presents:
                    raise ValueError(f"expected {presents} vkQueuePresentKHR calls")
                info = _emit(out, code, rows, names, _ranges(trace, rows, names, headless, staging))
        data.rename(out / "uploads.bin")
        for name in ("stream.hpp", "unpack.hpp", "addresses.hpp", "push_template.hpp", "immutable_samplers.hpp"):
            shutil.copyfile(NATIVE / name, out / name)
        for name in ("vulkan_assets.hpp", "vulkan_main.hpp"):
            shutil.copyfile(TEMPLATES / name, out / name)
        shutil.copyfile(observer / ("check.cpp" if headless or staging else "capture.cpp"), out / "capture.cpp")
        layer["layer"]["library_path"] = "./librgba.so"
        (out / manifest).write_text(json.dumps(layer, indent=2) + "\n")
        if buffer_size == benchmark_stream.HELIOS_HD_BYTES:
            import ray_trim

            return dict(info, readback="buffer", **ray_trim.readback(raw))
        with raw.open("rb") as f:
            return dict(info, readback="buffer" if staging else "linear" if headless else "present",
                        format="RGBA8", width=width, height=height, bytes=raw.stat().st_size,
                        sha256=hashlib.file_digest(f, "sha256").hexdigest())
