"""Replay a trusted non-presenting benchmark and read its final staging buffer."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from full_stream import prepare


ROOT = Path(__file__).resolve().parent
OBSERVER = ROOT / "tests" / "aster_readback"


def play_buffer(path: Path, size: int, ordinal: int = 1, frames=1, skip_waits=0, wait_stride=1) -> bytes:
    """Read the Nth coherent buffer of this size after the last vkQueueWaitIdle.

    InVitro2 and Aster Basin use 57,600 bytes of RGBA8. Helios writes two
    RGBA32F layers, 460,800 bytes before any application-side post-processing.
    """
    if size not in (4096, 57600, 460800) or not 1 <= ordinal <= 100000:
        raise ValueError("unsupported benchmark buffer size or ordinal")
    with TemporaryDirectory() as work:
        calls, data = prepare(path, Path(work))
        raw = Path(work) / "readback.raw"
        env = dict(
            os.environ,
            VK_LAYER_PATH=str(OBSERVER),
            VK_INSTANCE_LAYERS="VK_LAYER_MTKCarbon_check",
            MTK_CHECK_SIZE=str(size),
            MTK_CHECK_ORDINAL=str(ordinal),
            MTK_CHECK_FRAMES=str(frames),
            MTK_CHECK_SKIP=str(skip_waits),
            MTK_CHECK_STRIDE=str(wait_stride),
            MTK_CHECK_RAW=str(raw),
        )
        subprocess.run([ROOT / "native/mtk-full", calls, data, "--offscreen"], env=env, check=True)
        if not raw.is_file() or raw.stat().st_size != size * frames:
            raise ValueError("missing or incomplete Vulkan benchmark readback")
        return raw.read_bytes()
