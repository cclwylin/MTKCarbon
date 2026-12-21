"""Emit the compact Vulkan transfer and clear profiles as editable C++17."""

from contextlib import nullcontext
import math
from pathlib import Path
import shutil


_TEMPLATES = Path(__file__).resolve().parent / "cpp_templates"


def _runtime(out):
    shutil.copyfile(_TEMPLATES / "compact_transfer.hpp", out / "transfers.hpp")


def write_clear(out: Path, width: int, height: int, color: tuple[float, ...]):
    """The decoder supplies finite float32 values. Keep their exact round trip."""
    if len(color) != 4 or not all(map(math.isfinite, color)):
        raise ValueError("invalid clear color")
    _runtime(out)
    source = (_TEMPLATES / "compact_clear.cpp.in").read_text()
    source = source.replace("@WIDTH@", str(width)).replace("@HEIGHT@", str(height))
    (out / "main.cpp").write_text(source.replace("@RGBA@", ", ".join(f"{float(c)}f" for c in color)))


def write_transfer(out: Path, sizes: dict[int, int], batches: list):
    """Emit one call per checked operation and keep large uploads out of the compiler."""
    _runtime(out)
    indices = {key: i for i, key in enumerate(sizes)}
    has_uploads = any(op[0] in ("host", "update") for batch in batches for op in batch)
    with (out / "main.cpp").open("w") as code, (
        (out / "uploads.bin").open("wb") if has_uploads else nullcontext()
    ) as uploads:
        code.write('''#include "transfers.hpp"

int main() try {
    Transfers gpu(vk::QueueFlagBits::eGraphics | vk::QueueFlagBits::eCompute);
''')
        if has_uploads:
            code.write("    Uploads uploads;\n")
        for i, size in enumerate(sizes.values()):
            code.write(f"    gpu.addBuffer({size});  // Buffer {i}\n")
        for i, batch in enumerate(batches):
            code.write(f"\n    // Submission {i}\n")
            for op, *args in batch:
                if op == "copy":
                    src, dst, a, b, n = args
                    code.write(f"""    {{
        const VkBufferCopy region{{{a}, {b}, {n}}};
        const auto src = gpu.buffers.at({indices[src]}).range(region.srcOffset, region.size);
        const auto dst = gpu.buffers.at({indices[dst]}).range(region.dstOffset, region.size);
        if (src == dst && region.srcOffset < region.dstOffset + region.size &&
            region.dstOffset < region.srcOffset + region.size)
            throw std::runtime_error("overlapping copy");
        vkCmdCopyBuffer(gpu.begin(), src, dst, 1, &region);
        gpu.barrier();
    }}
""")
                    continue
                dst, offset, n, value = args
                buffer = f"gpu.buffers.at({indices[dst]})"
                if op == "fill":
                    call = f"vkCmdFillBuffer(gpu.begin(), dst, offset, size, 0x{value:08x}u)"
                elif op in ("host", "update"):
                    pos = uploads.tell()
                    uploads.write(value)
                    if op == "host":
                        code.write(f"""    {{
        constexpr VkDeviceSize offset = {offset}, size = {n};
        gpu.hostWrite({buffer}, offset, size, uploads.read({pos}, size));
    }}
""")
                        continue
                    call = f"vkCmdUpdateBuffer(gpu.begin(), dst, offset, size, uploads.read({pos}, size))"
                else:
                    raise ValueError(f"unsupported transfer: {op}")
                code.write(f"""    {{
        constexpr VkDeviceSize offset = {offset}, size = {n};
        const auto dst = {buffer}.range(offset, size, true);
        {call};
        gpu.barrier();
    }}
""")
            code.write("    gpu.submit();\n")
        code.write('''
    // Concatenated raw bytes, in buffer creation order.
    gpu.readback();
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\\n';
    return 1;
}
''')
