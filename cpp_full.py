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


def _emit(out, code, rows, names):
    # Store only complex parameter blocks. Deleting an explicit draw in the
    # generated source cannot shift a later call's argument or shader data.
    shaders = draws = dispatches = 0
    labels = {v: k for k, v in json.loads((NATIVE / "opcodes.json").read_text()).items()}
    labels[0x04020003] = "mapped memory update"
    with (out / "parameters.bin").open("wb") as params, (out / "main.cpp").open("w") as source:
        source.write("""// Single Vulkan frame, in execution order. The numbers in parameters(s, ...)
// are byte offsets into parameters.bin. See commands.cpp for the typed helpers.
// Edit draw counts, viewport and clear values below, or replace shader_*.spv.
#include "commands.hpp"

""")
        params.write(code[:20])
        for i, (start, op) in enumerate(rows):
            if not i % 512:
                if i:
                    source.write("}\n\n")
                source.write(f"static void part_{i // 512}(Stream& s) {{\n")
            end = rows[i + 1][0] if i + 1 < len(rows) else len(code)
            name = names.get(str(op), "")
            payload = code[start + 4:end]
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
            if name.startswith("vkCmdDraw"):
                source.write(f"    // Draw {draws}\n")
                draws += 1
            if name.startswith("vkCmdDispatch"):
                dispatches += 1
            source.write("    " + text.replace("\n", "\n    ") + "\n")
        source.write("}\n\nvoid render(Stream& s) {\n")
        for j in range((len(rows) + 511) // 512):
            source.write(f"    part_{j}(s);\n")
        source.write("}\n")
    return dict(commands=len(rows), draws=draws, dispatches=dispatches, shaders=shaders)


def export(trace, out, timeout, *, headless=False):
    """Replay a single present or a renderheadless linear image."""
    registry = Path(os.getenv("VK_XML") or Path(os.getenv("VULKAN_SDK", "/usr")) / "share/vulkan/registry/vk.xml")
    if not registry.is_file():
        raise ValueError("set VK_XML to the Vulkan registry matching your Vulkan headers")
    observer = ROOT / "tests/headless_observer" if headless else full.RGBA
    manifest = "check.json" if headless else "VkLayer_mtk_rgba.json"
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
        if headless:
            cmd.append("--offscreen")
            env["MTK_RENDER_RAW"] = str(raw)
        with (tmp / "records").open("w+b") as log:
            replay = subprocess.run(cmd, env=env, stderr=log, timeout=timeout)
            if replay.returncode:
                log.seek(max(0, log.tell() - 320))
                detail = log.read().decode(errors="replace").strip()
                if not headless and "incomplete stream" in detail:
                    raise NeedsTrim("expected one Vulkan present. Use trim for multi-frame captures. " + detail)
                raise ValueError("failed to replay the Vulkan frame. " + detail)
            if headless:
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
            (out / "commands.hpp").write_text(template.replace("@DECLARATIONS@", declarations))
            log.seek(0)
            with calls.open("rb") as fp, mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ) as code:
                presents = 0 if headless else 1
                rows = _index(log, code, presents)
                if any(op == 0x04000000 for _, op in rows):
                    raise ValueError("additional Vulkan instances are unsupported")
                if sum(names.get(str(op)) == "vkQueuePresentKHR" for _, op in rows) != presents:
                    raise ValueError(f"expected {presents} vkQueuePresentKHR calls")
                info = _emit(out, code, rows, names)
        data.rename(out / "uploads.bin")
        for name in ("stream.hpp", "unpack.hpp", "addresses.hpp", "push_template.hpp", "immutable_samplers.hpp"):
            shutil.copyfile(NATIVE / name, out / name)
        for name in ("vulkan_assets.hpp", "vulkan_main.hpp"):
            shutil.copyfile(TEMPLATES / name, out / name)
        shutil.copyfile(observer / ("check.cpp" if headless else "capture.cpp"), out / "capture.cpp")
        layer["layer"]["library_path"] = "./librgba.so"
        (out / manifest).write_text(json.dumps(layer, indent=2) + "\n")
        with raw.open("rb") as f:
            return dict(info, readback="linear" if headless else "present", format="RGBA8", width=width, height=height, bytes=raw.stat().st_size,
                        sha256=hashlib.file_digest(f, "sha256").hexdigest())
