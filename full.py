"""Independent Linux x86-64 end-to-end Vulkan workload profile."""

import ctypes
import json
import os
import platform
from pathlib import Path
import struct
import subprocess
import tempfile

import capture_zip
from writer import field, metadata, physical_device

ROOT = Path(__file__).resolve().parent
RGBA = ROOT / "tests/rgba"


_LAYERS = {
    "VK_LAYER_MTK_full": ROOT / "native/VkLayer_mtk_full.json",
    "VK_LAYER_MTK_render": ROOT / "native/VkLayer_mtk_render.json",
    "VK_LAYER_MTK_rgba": RGBA / "VkLayer_mtk_rgba.json",
    "VK_LAYER_MTKCarbon_check": ROOT / "tests/aster_readback/check.json",
    "VK_LAYER_MTK_render_check": ROOT / "tests/headless_observer/check.json",
}


def _layer_properties(name):
    # Only the explicit layers we launch, with their own advertised versions.
    layer = json.loads(_LAYERS[name].read_text())["layer"]
    if layer["name"] != name or layer.get("instance_extensions"):
        raise ValueError("unexpected Vulkan capture layer manifest")
    major, minor, patch = map(int, layer["api_version"].split("."))
    return struct.pack(
        "<IQ256sIIQ256sI", 101, 256, name.encode(), major << 22 | minor << 12 | patch,
        int(layer["implementation_version"]), 256, layer["description"].encode(), 0,
    )


def _manifest(layers=()):
    """Record the loader version and global instance extensions on this host."""
    vk = ctypes.CDLL("libvulkan.so.1")
    version = ctypes.c_uint32()
    if vk.vkEnumerateInstanceVersion(ctypes.byref(version)):
        raise ValueError("unable to query Vulkan version")

    class Extension(ctypes.Structure):
        _fields_ = [("name", ctypes.c_char * 256), ("version", ctypes.c_uint32)]

    count = ctypes.c_uint32()
    query = vk.vkEnumerateInstanceExtensionProperties
    if query(None, ctypes.byref(count), None) or count.value > 4096:
        raise ValueError("unable to count Vulkan instance extensions")
    extensions = (Extension * count.value)()
    if query(None, ctypes.byref(count), extensions) or count.value > len(extensions):
        raise ValueError("unable to enumerate Vulkan instance extensions")
    manifest = bytearray(struct.pack("<4IQ", 0x04020007, 126, version.value, 104, count.value))
    for ext in extensions[:count.value]:
        manifest.extend(struct.pack("<Q256sI", 256, ext.name, ext.version))
    if layers:
        manifest.extend(struct.pack("<IQ", 121, len(layers)))
        for name in layers:
            manifest.extend(_layer_properties(name))
    return manifest + bytes(4)


def _read(source, size):
    while size:
        chunk = source.read(min(size, 4 << 20))
        if not chunk:
            raise ValueError("truncated raw recording")
        yield chunk
        size -= len(chunk)


def _calls(source, size, prefix, block_size):
    # The call block layout is independent of the ZIP frame boundaries.
    while size:
        n = min(size, block_size)
        yield struct.pack("<I", n)
        yield prefix
        yield from _read(source, n - len(prefix))
        size -= n
        prefix = b""


def _data(data, size):
    # Thread 1 matches metadata() on the single, serialized calls stream.
    yield b"PVRT.SLE\xff\0\1\0" + field(0, field(1, struct.pack("<Q", 1)))
    with data.open("rb") as source:
        yield from _read(source, size)


def write(target, raw, *, queue_wait_frames=False, compression="zstd", data=None,
          process=None, layers=(), filename=None, align_buffers=False):
    with raw.open("rb") as f:
        intro = f.read(16384)
        offset = intro.find(struct.pack("<I", 0x04020000))
        if offset < 32 or offset % 4 or offset + 28 > len(intro):
            raise ValueError("missing physical device record")
        instance, count = struct.unpack_from("<QQ", intro, offset + 4)
        if not instance or not count or struct.unpack_from("<Q", intro, offset - 8)[0] != instance:
            raise ValueError("invalid instance handle")
        prefix = _manifest(layers)
        skip = 0
        if count == 1:
            if not struct.unpack_from("<Q", intro, offset + 20)[0]:
                raise ValueError("missing physical device handle")
        else:
            # Older standalone event logs carry only (instance, device).
            entry = bytearray(physical_device())
            struct.pack_into("<QQQ", entry, 4, instance, 1, count)
            prefix += intro[:offset] + entry
            skip = offset + 20
        f.seek(-20, os.SEEK_END)
        end = f.read()
        if end != struct.pack("<IQQ", 0x04000001, instance, 0):
            raise ValueError("incomplete recording")
        total = f.tell() - skip + len(prefix)
        data_size = data.stat().st_size if data is not None else 0
        if total + data_size > 3584 << 20:
            raise ValueError("full capture exceeds 3.5 GiB")
        f.seek(skip)
        # Match the process and OS fields without storing paths, argv or host names.
        host = os.uname()
        system = f"{host.sysname} {host.release} {host.version}"
        try:
            system = platform.freedesktop_os_release()["PRETTY_NAME"] + ": " + system
        except (AttributeError, OSError, KeyError):
            pass
        header = metadata(
            queue_wait_frames=queue_wait_frames,
            process=Path(process).name if process else "MTKCarbon",
            system=system if process else None,
            filename=Path(filename or target).name, compression=compression, align_buffers=align_buffers,
        )
        block_size = 2 << 20 if total > 512 << 20 else total
        blocks = (total + block_size - 1) // block_size

        def calls():
            yield header
            yield from _calls(f, total, prefix, block_size)

        parts = [("0.calls.pvrcbn.part", len(header) + total + 4 * blocks, calls())]
        if data is not None:
            parts.append(("0.data.pvrcbn.part", 28 + data_size, _data(data, data_size)))
        capture_zip.write(target, parts, compression)


def record(
    command,
    path,
    out,
    env,
    rgba,
    live_buffer=None,
    size=None,
    ordinal=1,
    frames=1,
    skip_waits=0,
    wait_stride=1,
    compression="zstd",
    filename=None,
    align_buffers=False,
):
    data = path.with_suffix(".data")
    if data.exists():
        raise ValueError("external capture data already exists")
    env["MTK_FULL_ALIGN_BUFFERS"] = "1" if align_buffers else "0"
    env.update(VK_INSTANCE_LAYERS="VK_LAYER_MTK_full", MTK_FULL_LOG=str(path), MTK_FULL_DATA=str(data))
    if rgba:
        if rgba.exists():
            raise ValueError("RGBA output already exists")
        env.update(
            VK_LAYER_PATH=env["VK_LAYER_PATH"] + ":" + str(RGBA),
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_full:VK_LAYER_MTK_rgba",
            MTK_RGBA_FRAMES=str(frames),
            MTK_RGBA_LAST_ONLY="0",
            MTK_RGBA_EXTENT=str(path.with_suffix(".extent")),
            MTK_RGBA=str(rgba.absolute()),
        )
    if live_buffer is not None:
        if live_buffer.exists() or size not in (4096, 57600, 460800) or ordinal < 1:
            raise ValueError("use a new output and a supported coherent buffer size/index")
        env.update(
            VK_LAYER_PATH=env["VK_LAYER_PATH"] + ":" + str(ROOT / "tests/aster_readback"),
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_full:VK_LAYER_MTKCarbon_check",
            MTK_CHECK_RAW=str(live_buffer.absolute()),
            MTK_CHECK_SIZE=str(size),
            MTK_CHECK_ORDINAL=str(ordinal),
            MTK_CHECK_FRAMES=str(frames),
            MTK_CHECK_SKIP=str(skip_waits),
            MTK_CHECK_STRIDE=str(wait_stride),
        )
    subprocess.run(command, check=True, env=env)
    if live_buffer is not None and (
        not live_buffer.is_file() or live_buffer.stat().st_size != size * frames
    ):
        raise ValueError("missing or incorrect live buffer readback")
    if not path.is_file():
        raise ValueError("missing Vulkan capture, check layer diagnostics")
    if rgba:
        extent(rgba, path.with_suffix(".extent"), frames)
    write(
        out, path, queue_wait_frames=live_buffer is not None and size == 57600 and frames > 1,
        compression=compression, data=data if data.exists() else None,
        align_buffers=align_buffers, process=command[0], filename=filename,
        layers=env["VK_INSTANCE_LAYERS"].split(":"),
    )


def extent(image, shape, frames):
    width, height = map(int, shape.read_text().split())
    if not (
        0 < width <= 4096 and 0 < height <= 4096 and image.stat().st_size == width * height * frames * 4
    ):
        raise ValueError("incorrect RGBA8 capture length or extent")
    return width, height


def play_with_extent(path, frames=1, *, last_only=False, report=None):
    """Validate the expected present count and return all frames or just the last."""
    import full_stream

    with tempfile.TemporaryDirectory() as temp:
        dest = Path(temp) / "frame.rgba"
        shape = Path(temp) / "extent"
        prepared = full_stream.prepare(path, Path(temp), detect_snapshot=last_only)
        if isinstance(prepared, full_stream.WindowSnapshot):
            import snapshot_trim

            calls, data = snapshot_trim.prepare_last_only(prepared, Path(temp), frames, report=report)
            del prepared  # Release the original snapshot before native replay.
            frames = 1  # The snapshot adapter emits only the final presentation.
            last_only = False
        else:
            calls, data = prepared
        env = dict(
            os.environ,
            VK_LAYER_PATH=str(RGBA),
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba",
            MTK_RGBA_FRAMES=str(frames),
            MTK_RGBA_LAST_ONLY="1" if last_only else "0",
            MTK_RGBA_EXTENT=str(shape),
            MTK_RGBA=str(dest),
        )
        subprocess.run([ROOT / "native/mtk-full", calls, data], check=True, env=env)
        width, height = extent(dest, shape, 1 if last_only else frames)
        return dest.read_bytes(), width, height


def play(path, frames=1):
    return play_with_extent(path, frames)[0]
