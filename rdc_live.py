"""Recapture live Vulkan commands from one trusted RenderDoc present on Linux.

The RenderDoc Python bindings can use a different Python ABI. The worker
replays with the presentation shim, recorder and RGBA observer in that order.
The final CPU readback is used only as an independent comparison.
"""

import json
import os
import shutil
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
NATIVE = ROOT / "native"
RGBA = ROOT / "tests/rgba"


def _read_present(rd, driver):
    actions = driver.GetRootActions()
    if not actions:
        raise ValueError("empty RenderDoc frame")
    pending = list(actions)
    presents = 0
    while pending:
        action = pending.pop()
        if action.flags & rd.ActionFlags.Present:
            presents += 1
        pending.extend(action.children)
    last = actions[-1]
    while last.children:
        last = last.children[-1]
    if presents != 1 or not last.flags & rd.ActionFlags.Present:
        raise ValueError("expected exactly one Vulkan present at the end of the capture")
    # RenderDoc 1.24's Vulkan ReadLogInitialisation has already replayed
    # the frame to this present. Seeking again would record every draw twice.
    target = last.copyDestination
    desc = next((t for t in driver.GetTextures() if t.resourceId == target), None)
    if desc is None or desc.msSamp != 1 or desc.depth != 1 or desc.arraysize != 1:
        raise ValueError("expected a single-sampled 2D present image")
    fmt = desc.format.Name()
    w, h = desc.width, desc.height
    if not (0 < w <= 4096 and 0 < h <= 4096):
        raise ValueError(f"unsupported present extent {w}x{h}")
    if fmt not in {
        "R8G8B8A8_UNORM",
        "B8G8R8A8_UNORM",
        "R8G8B8A8_SRGB",
        "B8G8R8A8_SRGB",
        "R8G8B8A8_UNORM_SRGB",
        "B8G8R8A8_UNORM_SRGB",
    }:
        raise ValueError(f"unsupported present format {fmt}")
    # Only this transfer should trigger a GPU-to-GPU copy to the swapchain.
    os.environ["MTK_RDC_GET"] = "1"
    try:
        data = bytearray(driver.GetTextureData(target, rd.Subresource()))
    finally:
        del os.environ["MTK_RDC_GET"]
    if len(data) != w * h * 4:
        raise ValueError("incomplete RenderDoc readback")
    if fmt.startswith("B8"):
        data[::4], data[2::4] = data[2::4], data[::4]
    return data, {
        "renderdoc": rd.GetVersionString(),
        "source_frame": driver.GetFrameInfo().frameNumber,
        "present_event": last.eventId,
        "width": w,
        "height": h,
        "source_format": fmt,
    }


def _replay(source):
    try:
        import renderdoc as rd
    except ImportError as exc:
        raise ValueError("choose a --rdc-python with the RenderDoc Python module") from exc
    # Disable the separate probe instance. The recorder starts at the
    # application's replay instance and ends with its matching destruction.
    options = rd.GlobalEnvironment()
    options.enumerateGPUs = False
    rd.InitialiseReplay(options, [])
    try:
        cap = rd.OpenCaptureFile()
        try:
            status = cap.OpenFile(source, "", None)
            if status != rd.ResultCode.Succeeded:
                raise ValueError(f"RenderDoc could not open capture: {status}")
            if cap.DriverName() != "Vulkan":
                raise ValueError("RenderDoc live import requires Vulkan")
            status, driver = cap.OpenCapture(rd.ReplayOptions(), None)
            if status != rd.ResultCode.Succeeded:
                raise ValueError(f"RenderDoc replay failed: {status}")
            try:
                return _read_present(rd, driver)
            finally:
                driver.Shutdown()
        finally:
            cap.Shutdown()
    finally:
        rd.ShutdownReplay()


def convert(source: Path, dest: Path, python: str, timeout: int = 1800) -> dict:
    """Publish a bundle only when the source, live present and replay match byte for byte."""
    import full
    import full_stream
    from trim import command, env_for, observe

    source = Path(source).resolve(strict=True)
    dest = Path(dest).absolute()
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    if timeout <= 0:
        raise ValueError("require a positive timeout")
    interpreter = shutil.which(python)
    if not interpreter:
        raise ValueError(f"cannot find --rdc-python {python}")
    for path in (
        NATIVE / "librdc_shim.so",
        NATIVE / "libfull.so",
        NATIVE / "mtk-full",
        RGBA / "librgba.so",
    ):
        if not path.is_file():
            raise ValueError(f"build {path.relative_to(ROOT)} first")

    with TemporaryDirectory(dir=dest.parent) as folder:
        work = Path(folder)
        raw = work / "commands"
        live = work / "live.rgba"
        restored = work / "replay.rgba"
        candidate = work / "frame.pvrcbn"
        env = env_for(None)
        env["DISABLE_VULKAN_RENDERDOC_CAPTURE_1_24"] = "1"
        record = observe(env, live, 1)
        record.update(
            VK_LAYER_PATH=os.pathsep.join((str(NATIVE), str(RGBA))),
            VK_INSTANCE_LAYERS="VK_LAYER_MTK_rdc:VK_LAYER_MTK_full:VK_LAYER_MTK_rgba",
            MTK_FULL_LOG=str(raw),
            MTK_RGBA_EXTENT=str(work / "live.extent"),
        )
        log = command(
            [Path(interpreter).absolute(), "-B", Path(__file__).resolve(), source],
            work,
            record,
            timeout,
        )
        if log.count("MTK RDC: presented live image") != 1 or not raw.is_file():
            raise ValueError(f"missing live Vulkan capture: {log[-600:]}")
        info = json.loads((work / "source.json").read_text())
        control = (work / "source.rgba").read_bytes()
        size = info["width"], info["height"]
        if full.extent(live, work / "live.extent", 1) != size or live.read_bytes() != control:
            raise ValueError("live Vulkan swapchain differs from RenderDoc present")
        full.write(candidate, raw)
        calls, data = full_stream.prepare(candidate, work)
        playback = observe(env, restored, 1)
        playback["MTK_RGBA_EXTENT"] = str(work / "replay.extent")
        command([NATIVE / "mtk-full", calls, data], work, playback, timeout)
        replay = restored.read_bytes()
        if full.extent(restored, work / "replay.extent", 1) != size or replay != control:
            raise ValueError("MTKCarbon replay differs from RenderDoc present")
        info.update(
            backend="RenderDoc Vulkan replay",
            source_frame_sha256=[sha256(control).hexdigest()],
            frame_sha256=[sha256(replay).hexdigest()],
        )
        os.link(candidate, dest)
    return info


if __name__ == "__main__":
    # Save the oracle after the recorder and the RenderDoc driver have shut down.
    pixels, details = _replay(sys.argv[1])
    with Path("source.rgba").open("xb") as f:
        f.write(pixels)
    with Path("source.json").open("x") as f:
        json.dump(details, f)
