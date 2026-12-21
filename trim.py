"""Frame and draw selection for trusted Linux Vulkan and GLES captures."""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path

import full
import full_stream
import trim_regions

ROOT = Path(__file__).resolve().parent
RGBA = ROOT / "tests/rgba"
GFX = "VK_LAYER_LUNARG_gfxreconstruct"


def interval(value):
    match = re.fullmatch(r"([0-9]{1,9})(?:[-:]([0-9]{1,9}))?", value)
    if match:
        first = int(match[1])
        last = int(match[2] or match[1])
        if first <= last:
            return first, last
    raise argparse.ArgumentTypeError("use a nonnegative index or inclusive FIRST-LAST range")


def register(subs):
    convert = subs.add_parser("convert", help="convert a complete Vulkan .gfxr or .rdc to .pvrcbn")
    trim = subs.add_parser(
        "trim", help="select frames and draws into .pvrcbn (plus .json for multi-frame to single-frame)"
    )
    for p in (convert, trim):
        p.add_argument("input", type=Path)
        p.add_argument("-o", "--output", type=Path, required=True)
        p.add_argument(
            "--gfx-root",
            type=Path,
            default=os.getenv("GFXROOT"),
            help="GFXReconstruct prefix with bin/, lib/ and share/vulkan/",
        )
        p.add_argument(
            "--rdc-python",
            default=os.getenv("RDC_PYTHON", "python3.11"),
            help="Python interpreter with RenderDoc bindings (default python3.11)",
        )
        p.add_argument("--timeout", type=int, default=1800, help="seconds per replay")
        p.set_defaults(func=execute)
    convert.set_defaults(span=None, draws=None)
    p = trim
    p.add_argument(
        "--reference-raw", type=Path,
        help="verify with an original In Vitro or Aster RGBA8 frame, or two Helios RGBA32F planes",
    )
    p.add_argument(
        "--frame",
        "--frames",
        "--frame-range",
        dest="span",
        type=interval,
        required=True,
        help="zero-based frame or inclusive FIRST-LAST",
    )
    p.add_argument(
        "--draw",
        "--draws",
        "--draw-range",
        dest="draws",
        type=interval,
        help="zero-based draw or inclusive FIRST-LAST within one frame",
    )


def env_for(prefix):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            (
                "GFXRECON_",
                "MTK_",
                "PVRCARBON_",
                "VK_INSTANCE_LAYERS",
                "VK_LAYER_",
                "VK_ADD_LAYER_",
                "LD_PRELOAD",
            )
        )
    }
    env.setdefault("LP_NUM_THREADS", "1")
    env.setdefault("OMP_NUM_THREADS", "1")
    if prefix:
        prefix = prefix.resolve(strict=True)
        env["PATH"] = str(prefix / "bin") + os.pathsep + env.get("PATH", "")
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            filter(
                None,
                [
                    str(prefix / "lib/x86_64-linux-gnu"),
                    str(prefix / "lib64"),
                    str(prefix / "lib"),
                    env.get("LD_LIBRARY_PATH"),
                ],
            )
        )
        env["GFXLAYER"] = str(prefix / "share/vulkan/explicit_layer.d")
    return env


def command(argv, work, env, timeout):
    p = subprocess.run(
        argv,
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    text = p.stdout.decode(errors="replace")
    errors = [line for line in text.splitlines() if "[gfxrecon] ERROR" in line or "MTK_RGBA:" in line]
    if p.returncode or errors:
        raise ValueError(f"{argv[0]} exited {p.returncode}: " + (errors[0] if errors else text[-800:]))
    return text


def gfx_count(path, work, env, timeout):
    text = command(["gfxrecon-info", path], work, env, timeout)
    fields = re.findall(r"Total frames:\s*(\d+)", text)
    if len(fields) != 1:
        raise ValueError("gfxrecon-info did not provide a unique frame count")
    return int(fields[0])


def gfx_replay(path):
    return ["gfxrecon-replay", "--wsi", "headless", path]


def observe(env, dest, count, capture=False):
    layers, paths = [], []
    if capture:
        layers.append(GFX)
        if env.get("GFXLAYER"):
            paths.append(env["GFXLAYER"])
    layers.append("VK_LAYER_MTK_rgba")
    paths.append(str(RGBA))
    settings = dict(
        env, VK_INSTANCE_LAYERS=os.pathsep.join(layers), MTK_RGBA=str(dest), MTK_RGBA_FRAMES=str(count)
    )
    if capture and not env.get("GFXLAYER"):
        # Add our observer while keeping system-installed layers discoverable.
        settings["VK_ADD_LAYER_PATH"] = str(RGBA)
    else:
        settings["VK_LAYER_PATH"] = os.pathsep.join(paths)
    return settings


def observe_frame(env, dest, count, capture=False):
    settings = observe(env, dest, count, capture)
    settings["MTK_RGBA_EXTENT"] = str(dest.with_suffix(".extent"))
    return settings


def pixels(path, count):
    if not path.is_file() or not path.stat().st_size or path.stat().st_size % (4 * count):
        raise ValueError("expected complete RGBA8 frames from a readable swapchain")
    return path.stat().st_size // count


def compare(src, offset, dst, n):
    size = pixels(src, offset + n)
    if size != pixels(dst, n):
        raise ValueError("frame byte size changed")
    hashes = []
    with src.open("rb") as a, dst.open("rb") as b:
        a.seek(size * offset)
        for i in range(n):
            data = a.read(size)
            if len(data) != size or data != b.read(size):
                raise ValueError(f"RGBA8 mismatch in output frame {i}")
            hashes.append(sha256(data).hexdigest())
    return hashes


def export_vk(args, work, output, *, prepared=None, total=None):
    first, last = args.span
    n = last - first + 1
    env = env_for(args.gfx_root)
    for tool in ("gfxrecon-replay", "gfxrecon-info"):
        if not shutil.which(tool, path=env["PATH"]):
            raise ValueError(f"install GFXReconstruct or provide --gfx-root, missing {tool}")
    direct = False
    if prepared is None:
        if total is None:
            total = gfx_count(args.input, work, env, args.timeout)
        direct = first == 0 and last + 1 == total and args.draws is None
        if last >= total:
            raise ValueError("frame range exceeds GFXR input")
        src = gfx_replay(args.input)
    else:
        calls, data = prepared
        src = [ROOT / "native/mtk-full", calls, data, "--all-presents"]

    # GFXReconstruct captures a checkpoint containing the state preceding
    # the requested range. Its frame counter starts at one. Keep the observer
    # below the capture layer so the checkpoint never records verification work.
    reference = work / "source.rgba"
    if direct:
        command(src, work, observe_frame(env, reference, n), args.timeout)
        stage = args.input
        restored = reference
        result = {"backend": "GFXReconstruct"}
    else:
        settings = observe_frame(env, reference, last + 1, capture=True)
        frames = str(first + 1) if first == last else f"{first + 1}-{last + 1}"
        settings.update(
            GFXRECON_CAPTURE_FILE=str(work / "range.gfxr"),
            GFXRECON_CAPTURE_FILE_TIMESTAMP="false",
            GFXRECON_CAPTURE_FRAMES=frames,
            GFXRECON_CAPTURE_COMPRESSION_TYPE="NONE",
        )
        source_log = command(src, work, settings, args.timeout)
        if prepared is not None and n == 1:
            counts = re.findall(r"MTKCarbon: replayed [0-9]+ records, (\d+) presents\b", source_log)
            if len(counts) != 1:
                raise ValueError("unable to determine Vulkan source frame count")
            total = int(counts[0])
        found = list(work.glob("range*.gfxr"))
        if len(found) != 1 or gfx_count(found[0], work, env, args.timeout) != n:
            raise ValueError("missing or incomplete state capture")
        stage = found[0]
        restored = work / "restored.rgba"
        command(gfx_replay(stage), work, observe_frame(env, restored, n), args.timeout)
        if full.extent(reference, reference.with_suffix(".extent"), last + 1) != full.extent(
            restored, restored.with_suffix(".extent"), n
        ):
            raise ValueError("GFXReconstruct checkpoint changed frame dimensions")
        result = {
            "backend": "GFXReconstruct",
            "source_frame_sha256": compare(reference, first, restored, n),
        }
        if args.draws is not None:
            import gfx_draw

            filtered = work / "draw.gfxr"
            result["selection"] = gfx_draw.filter_draws(stage, filtered, *args.draws)
            stage = filtered
            if gfx_count(stage, work, env, args.timeout) != n:
                raise ValueError("draw selection changed the frame count")
            restored = work / "selected.rgba"
            command(gfx_replay(stage), work, observe_frame(env, restored, n), args.timeout)

    check = work / "output.rgba"
    annotate = n == 1 and total is not None and total > 1
    record_log = command(
        [
            ROOT / "MTKCarbon",
            "record",
            "--profile",
            "full",
            "--frames",
            str(n),
            "-o",
            output,
            "--",
            *gfx_replay(stage),
        ],
        work,
        dict(env, MTK_TRIM_PACKETS="1") if annotate else env,
        args.timeout,
    )
    playback = command(
        [ROOT / "MTKCarbon", "play", "--profile", "full", "--frames", str(n), "-o", check, output],
        work,
        env,
        args.timeout,
    )
    report = json.loads(playback.rstrip().splitlines()[-1])
    size = full.extent(reference, reference.with_suffix(".extent"), last + 1)
    if size != (report["width"], report["height"]) or size != full.extent(
        restored, restored.with_suffix(".extent"), n
    ):
        raise ValueError("output dimensions differ from source")
    result["width"], result["height"] = size
    result["frame_sha256"] = compare(restored, 0, check, n)
    if annotate:
        result["source_frames"] = total
        result["regions"] = trim_regions.vulkan(record_log, playback, first)
    if direct:
        result["source_frame_sha256"] = result["frame_sha256"]
    return result


def export_rdc(args, work, output):
    import rdc_live

    if args.span != (0, 0):
        raise ValueError("a single-present RenderDoc capture has only local frame 0")
    if args.draws is None:
        return rdc_live.convert(args.input, output, args.rdc_python, args.timeout)

    # Establish the unmodified RenderDoc reference before filtering draws.
    # Use the same submitted-command ordering as native Vulkan inputs.
    source = work / "renderdoc.pvrcbn"
    reference = rdc_live.convert(args.input, source, args.rdc_python, args.timeout)
    result = export_vk(args, work, output, prepared=full_stream.prepare(source, work))
    if result["source_frame_sha256"] != reference["frame_sha256"]:
        raise ValueError("GFXReconstruct checkpoint differs from the RenderDoc present")
    reference.update(result)
    reference["backend"] = "RenderDoc Vulkan replay + GFXReconstruct"
    return reference


def execute(args):
    args.input = args.input.resolve(strict=True)
    dest = args.output.absolute()
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"output already exists: {dest}")
    if args.timeout <= 0:
        raise ValueError("require a positive timeout")
    if dest.suffix.lower() != ".pvrcbn":
        raise ValueError("output extension must be .pvrcbn")
    with args.input.open("rb") as f:
        magic = f.read(4)
    from_gfx, from_rdc = magic == b"GFXR", magic == b"RDOC"
    if args.span is None and from_rdc:
        args.span = (0, 0)
    if args.span is None and not from_gfx:
        raise ValueError("convert requires .gfxr or .rdc input. Use trim for a .pvrcbn frame range")
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".mtk-trim-") as tmp:
        work = Path(tmp)
        output = work / "out.pvrcbn"
        count = None
        if args.span is None:
            count = gfx_count(args.input, work, env_for(args.gfx_root), args.timeout)
            args.span = (0, count - 1)
        first, last = args.span
        if not 0 <= first <= last < 1000:
            raise ValueError("require a frame index in 0..999")
        if args.draws is not None and first != last:
            raise ValueError("select a single frame for draw trimming")
        prepared = None
        ray = staging = False
        if not from_gfx and not from_rdc:
            prepared = full_stream.prepare(args.input, work, detect_gles=True, detect_snapshot=True)
            if isinstance(prepared, tuple):
                import ray_stream

                ray = ray_stream.matches(args.input, prepared)
                if not ray:
                    import offscreen_trim

                    staging = offscreen_trim.matches(args.input, prepared)
        if getattr(args, "reference_raw", None) is not None and not (ray or staging):
            raise ValueError("--reference-raw requires a supported offscreen benchmark")
        if from_rdc:
            data = export_rdc(args, work, output)
        elif from_gfx:
            data = export_vk(args, work, output, total=count)
        elif prepared is None:
            import gles_trim

            data = gles_trim.trim(args.input, output, first, last, args.draws)
        elif isinstance(prepared, full_stream.WindowSnapshot):
            import snapshot_trim

            if first != last or args.draws is not None:
                raise ValueError("windowed Vulkan snapshots support one whole frame at a time")
            data = snapshot_trim.trim(prepared, work, output, dest.name, first, args.timeout)
        elif staging:
            if first != last or args.draws is not None:
                raise ValueError("offscreen benchmarks support one whole frame at a time")
            data = offscreen_trim.trim(args, prepared, work, output)
        elif ray:
            import ray_trim

            if first != last or args.draws is not None:
                raise ValueError("offscreen RT captures support one whole frame at a time")
            data = ray_trim.trim(args, prepared, work, output)
        else:
            data = export_vk(args, work, output, prepared=prepared)
        info = {
            "source": str(args.input),
            "output": str(dest),
            "frame_range": [first, last],
            "draw_range": args.draws,
            "frames": last - first + 1,
            "bytes": output.stat().st_size,
            "result": data,
        }
        trim_regions.publish(output, dest, info)
        print(json.dumps(info, ensure_ascii=False))
