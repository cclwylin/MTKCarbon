"""Replay a trusted non-presenting benchmark and read its final staging buffer."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from full_stream import prepare


ROOT = Path(__file__).resolve().parent
OBSERVER = ROOT / "tests" / "aster_readback"
HELIOS_HD_BYTES = 2 * 1920 * 1080 * 16
HD_RGBA8_BYTES = 1920 * 1080 * 4
BUFFER_SIZES = (4096, 57600, 460800, HD_RGBA8_BYTES, HELIOS_HD_BYTES)


def observe(env, raw, size, ordinal=1, frames=1, skip_waits=0, wait_stride=1):
    """Select the completed queue waits at which the staging buffer is read."""
    if size not in BUFFER_SIZES or not 1 <= ordinal <= 100000:
        raise ValueError("unsupported benchmark buffer size or ordinal")
    return dict(
        env,
        VK_LAYER_PATH=str(OBSERVER),
        VK_INSTANCE_LAYERS="VK_LAYER_MTKCarbon_check",
        MTK_CHECK_SIZE=str(size),
        MTK_CHECK_ORDINAL=str(ordinal),
        MTK_CHECK_FRAMES=str(frames),
        MTK_CHECK_SKIP=str(skip_waits),
        MTK_CHECK_STRIDE=str(wait_stride),
        MTK_CHECK_RAW=str(raw),
    )


def play_buffer(path: Path, size: int, ordinal: int = 1, frames=1, skip_waits=0,
                wait_stride=1, *, last_only=False) -> bytes:
    """Read the Nth coherent buffer of this size after the last vkQueueWaitIdle.

    InVitro2 and Aster Basin use 57,600 or 8,294,400 bytes of RGBA8. Helios writes two
    RGBA32F layers, 460,800 bytes at 160x90 or 66,355,200 bytes at 1920x1080.
    """
    with TemporaryDirectory() as work:
        raw = Path(work) / "readback.raw"
        if last_only:
            if size != HELIOS_HD_BYTES or ordinal != 1 or skip_waits or wait_stride != 1:
                raise ValueError("--last-only offscreen requires Helios HD, ordinal 1, without sampling")
            import ray_batch

            calls, data = ray_batch.prepare_last_only(path, Path(work), frames)
            frames = 1
        env = observe(os.environ, raw, size, ordinal, frames, skip_waits, wait_stride)
        if not last_only:
            calls, data = prepare(path, Path(work))
        subprocess.run([ROOT / "native/mtk-full", calls, data, "--offscreen"], env=env, check=True)
        if not raw.is_file() or raw.stat().st_size != size * frames:
            raise ValueError("missing or incomplete Vulkan benchmark readback")
        return raw.read_bytes()
