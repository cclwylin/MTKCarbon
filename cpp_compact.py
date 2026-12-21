"""Generate standalone C++17 for the validated, single-frame Vulkan profiles."""

from pathlib import Path
import shutil
import struct

import bundle
import clear
import compute
import cpp_transfer
import reader
import render_headless
import transfer
import triangle


ROOT = Path(__file__).resolve().parent


def _spirv(out, name, data):
    """Keep SPIR-V in its own compile-time array, away from editable frame state."""
    words = (f"0x{word:08x}u" for word, in struct.iter_unpack("<I", data))
    (out / f"{name}.inc").write_text(_rows(list(words), 8) + "\n")


def _rows(items, columns):
    return "\n".join("        " + ", ".join(items[i:i + columns]) + ","
                     for i in range(0, len(items), columns))


def _source(out, header, frame):
    # Inline the same Vulkan implementation used by the native worker. Only
    # the worker's stdin adapter is replaced with typed C++ initializers.
    code = (ROOT / "native" / header).read_text().removeprefix("#pragma once\n")
    (out / "main.cpp").write_text(
        "// Edit the captured frame in main() below. Shader words are in the .inc files.\n"
        + code + "\nint main() try {\n" + frame +
        """    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\\n';
    return 1;
}
""")
    shutil.copyfile(ROOT / "examples" / "SaschaWillems-LICENSE.md", out / "SaschaWillems-LICENSE.md")


def _compute(out, part):
    payload, size = compute._decode(part)
    code_size, _, limit, x, y, z = struct.unpack_from("<6I", payload)
    _spirv(out, "compute", payload[24:24 + code_size])
    inputs = [str(word) for word, in struct.iter_unpack("<I", payload[24 + code_size:])]
    _source(out, "compute.hpp", f"""    compute::Work w{{}};
    w.limit = {limit};  // Specialization constant 0 (element count).
    w.x = {x};
    w.y = {y};
    w.z = {z};
    w.input = {{
{_rows(inputs, 8)}
    }};
    w.bytes = static_cast<uint32_t>(w.input.size() * sizeof(uint32_t));
    w.code = {{
#include "compute.inc"
    }};
    compute::run(w);
""")
    return dict(format="uint32", bytes=size, groups=[x, y, z])


def _indexed(out, part, headless):
    payload = (render_headless if headless else triangle).decode(part)
    header = struct.Struct("<II4f3I2I" if headless else "<II4fI2I")
    width, height, *params = header.unpack_from(payload)
    clear_color = ", ".join(f"{v}f" for v in params[:4])
    counts = params[4:-2]
    vert_bytes, frag_bytes = params[-2:]
    geometry = struct.Struct("<18f3I48f")
    values = geometry.unpack_from(payload, header.size)
    vertices = [f"{v}f" for v in values[:18]]
    indices = ", ".join(map(str, values[18:21]))
    matrices = [f"{v}f" for v in values[21:]]
    start = header.size + geometry.size
    _spirv(out, "vertex", payload[start:start + vert_bytes])
    _spirv(out, "fragment", payload[start + vert_bytes:start + vert_bytes + frag_bytes])
    meaning = "One MVP push constant per draw" if headless else "Projection, model and view uniforms"
    _source(out, "indexed_draw.hpp", f"""    indexed::Frame<{str(headless).lower()}> f{{}};
    f.width = {width};
    f.height = {height};
    f.clear = {{{clear_color}}};
    f.counts = {{{", ".join(map(str, counts))}}};  // Index count per draw. Use 0 to disable.
    f.vertices = {{  // Position XYZ, color RGB.
{_rows(vertices, 6)}
    }};
    f.indices = {{{indices}}};
    f.matrices = {{  // {meaning}, column-major.
{_rows(matrices, 4)}
    }};
    f.vert = {{
#include "vertex.inc"
    }};
    f.frag = {{
#include "fragment.inc"
    }};
    f.vertBytes = sizeof(f.vert);
    f.fragBytes = sizeof(f.frag);
    indexed::draw(f);
""")
    return dict(width=width, height=height, format="RGBA8", bytes=width * height * 4, index_counts=counts)


def export(trace: Path, profile: str, out: Path, *, timeout=1800) -> dict:
    """Write into the caller's empty staging directory."""
    parts = list(bundle.read_parts(trace, max_calls=512 << 20))
    if len(parts) != 1:
        raise ValueError("compact Vulkan export requires one calls part")
    part = parts[0][1]
    if profile == "transfer":
        sizes, batches = reader.transfers(part)
        transfer.validate(sizes, batches)
        cpp_transfer.write_transfer(out, sizes, batches)
        return dict(format="raw", bytes=sum(sizes.values()), buffer_sizes=list(sizes.values()))
    if profile == "clear":
        width, height, color = clear._decode(part)
        cpp_transfer.write_clear(out, width, height, color)
        return dict(width=width, height=height, format="RGBA8", bytes=width * height * 4)
    if profile == "compute":
        return _compute(out, part)
    if profile == "renderheadless" and render_headless.has_linear_readback(part):
        import cpp_full

        return cpp_full.export(trace, out, timeout, headless=True)
    if profile in ("triangle", "renderheadless"):
        return _indexed(out, part, profile == "renderheadless")
    raise ValueError(f"unknown compact profile: {profile}")
