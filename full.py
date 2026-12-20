"""Independent Linux x86-64 end-to-end Vulkan workload profile."""

import ctypes
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import zipfile

from writer import physical_device, metadata

ROOT = Path(__file__).resolve().parent
RGBA = ROOT / "tests/rgba"


def write(target, raw, *, queue_wait_frames=False):
    # Expand the device identification emitted at CreateInstance. Handles are
    # tokens equal to the ones used by the remainder of this live recording.
    with raw.open("rb") as f:
        intro = f.read(16384)
        offset = intro.find(struct.pack("<I", 0x04020000))
        if offset < 32 or offset % 4 or offset + 20 > len(intro):
            raise ValueError("missing physical device record")
        instance, device = struct.unpack_from("<QQ", intro, offset + 4)
        if not instance or not device or struct.unpack_from("<Q", intro, offset - 8)[0] != instance:
            raise ValueError("invalid instance handle")
        entry = bytearray(physical_device())
        struct.pack_into("<QQQ", entry, 4, instance, 1, device)
        f.seek(-20, os.SEEK_END)
        end = f.read()
        if end != struct.pack("<IQQ", 0x04000001, instance, 0):
            raise ValueError("incomplete recording")
        version = ctypes.c_uint32()
        if ctypes.CDLL("libvulkan.so.1").vkEnumerateInstanceVersion(ctypes.byref(version)):
            raise ValueError("unable to query Vulkan version")
        manifest = struct.pack("<4I", 0x04020007, 126, version.value, 0)
        total = f.tell() + len(entry) - 20 + len(manifest)
        if total > 3584 << 20:
            raise ValueError("full capture exceeds 3.5 GiB")
        f.seek(offset + 20)
        with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            with z.open("0.calls.pvrcbn.part", "w", force_zip64=(total >= 2000 << 20)) as out:
                out.write(metadata(queue_wait_frames=queue_wait_frames))
                prefix = manifest + intro[:offset] + entry
                # Split large streams at the vendor's 2 MiB block boundaries.
                block_limit = min(total, 2 << 20) if total > 512 << 20 else total
                while total:
                    n = min(total, block_limit)
                    payload = prefix + f.read(n - len(prefix))
                    if len(payload) != n:
                        raise ValueError("truncated raw recording")
                    out.write(struct.pack("<I", n))
                    out.write(payload)
                    total -= n
                    prefix = b""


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
):
    env.update(VK_INSTANCE_LAYERS="VK_LAYER_MTK_full", MTK_FULL_LOG=str(path))
    if rgba:
        if rgba.exists():
            raise ValueError("RGBA output already exists")
        env.update(
            VK_LAYER_PATH=env["VK_LAYER_PATH"] + ":" + str(RGBA),
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_full:VK_LAYER_MTK_rgba",
            MTK_RGBA_FRAMES=str(frames),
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
    write(out, path, queue_wait_frames=live_buffer is not None and size == 57600 and frames > 1)


def extent(image, shape, frames):
    width, height = map(int, shape.read_text().split())
    if not (
        0 < width <= 4096 and 0 < height <= 4096 and image.stat().st_size == width * height * frames * 4
    ):
        raise ValueError("incorrect RGBA8 capture length or extent")
    return width, height


def play_with_extent(path, frames=1):
    import full_stream

    with tempfile.TemporaryDirectory() as temp:
        dest = Path(temp) / "frame.rgba"
        shape = Path(temp) / "extent"
        calls, data = full_stream.prepare(path, Path(temp))
        env = dict(
            os.environ,
            VK_LAYER_PATH=str(RGBA),
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_rgba",
            MTK_RGBA_FRAMES=str(frames),
            MTK_RGBA_EXTENT=str(shape),
            MTK_RGBA=str(dest),
        )
        subprocess.run([ROOT / "native/mtk-full", calls, data], check=True, env=env)
        width, height = extent(dest, shape, frames)
        return dest.read_bytes(), width, height


def play(path, frames=1):
    return play_with_extent(path, frames)[0]
