#!/usr/bin/env python3
"""Reproduce five Helios HD frame comparisons using only MTKCarbon.

Run with --source SOURCE.pvrcbn --scratch NEW_DIR. The source replay keeps
every acceleration structure update, SBT write, camera push and wait through
frame 40. Only unselected ray launches are removed. The Helios decoder must
prove full instance updates and sampling from zero before this optimization.
Use --dense to execute all 41 source launches. This is also the fallback
when an unfamiliar shader could have different accumulation semantics.
Requires Pillow and NumPy for independent RGBA8 PNG checks of both planes.
"""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import benchmark_stream
import cpp_export
import cpp_ray
import full_stream
import ray_stream
import ray_trim
from trim import env_for

SIZE = benchmark_stream.HELIOS_HD_BYTES
STEP = 10
FRAMES = range(0, 41, STEP)
HELIOS_SHADERS = (
    "846042ee9e11a9303da83a1591dec6e614aaada54ff9d569739b7a317385f8d7",
    "47c00cf02ad1fe035c43a243fbd5e8bc97486d8156af8b4f9b467d0b04caeac0",
    "a8695917d431bc8328bd5ad4c69e6f6cd3dd6087aae5382ef79100fd10c0be96",
)


def known_shaders(stream):
    """Only this V4 shader set is known to overwrite both outputs at sample zero."""
    # ray_stream enforces the exact vkCreateShaderModule packet size and word count.
    return tuple(hashlib.sha256(stream.packet(uid)[60:-28]).hexdigest()
                 for uid, name in enumerate(stream.names) if name == "vkCreateShaderModule") == HELIOS_SHADERS


def sparse_commands(stream, prefix, step, last):
    """Remove only intermediate launches from an already verified original prefix."""
    out = bytearray(prefix)
    for frame in reversed(range(last + 1)):
        if not frame % step:
            continue
        uid = stream.names.index("vkCmdTraceRaysKHR", stream.bounds[frame], stream.bounds[frame + 1])
        start = 20 + stream.offsets[uid] - stream.offsets[stream.device]
        packet = stream.packet(uid)
        if out[start:start + len(packet)] != packet:
            raise ValueError("ray launch does not match the original command at its exact offset")
        del out[start:start + len(packet)]
    return out


def reference(source, work, timeout, dense):
    stream = ray_stream.Stream(source)
    dense = dense or not known_shaders(stream)
    if len(stream.bounds) - 1 <= FRAMES[-1]:
        raise ValueError("not enough Helios frames for 0, 10, 20, 30, 40")
    calls, data = stream.reference(FRAMES[-1], full_stream.prepare(source, work), work)
    if not dense:
        packets = sparse_commands(stream, calls.read_bytes(), STEP, FRAMES[-1])
        calls = work / "sampled.calls"
        calls.write_bytes(packets)
    raw = work / "source.raw"
    env = benchmark_stream.observe(env_for(None), raw, SIZE, frames=len(FRAMES), wait_stride=STEP)
    subprocess.run([ROOT / "native/mtk-full", calls, data, "--offscreen"],
                   env=env, check=True, timeout=timeout)
    if raw.stat().st_size != SIZE * len(FRAMES):
        raise ValueError("incomplete or extra Helios reference frames")
    if not dense:
        # Independent control with every original packet up to the first wait.
        with tempfile.TemporaryDirectory(dir=work) as temp:
            folder = Path(temp)
            first = stream.reference(0, (calls, data), folder)
            control = folder / "first.raw"
            ray_trim._replay(first, control, folder, timeout)
            with raw.open("rb") as src:
                if src.read(SIZE) != control.read_bytes():
                    raise ValueError("first Helios sample differs from full source replay")
    return raw, "dense" if dense else "selected launches"


def compare_repeats(raw, output, repeat):
    """Both planes, including all four channels, must match on every iteration."""
    digest = []
    with output.open("rb") as rendered:
        for index in range(repeat):
            h = hashlib.sha256()
            with raw.open("rb") as reference:
                while chunk := reference.read(1 << 20):
                    actual = rendered.read(len(chunk))
                    if actual != chunk:
                        raise ValueError(f"Helios output differs at repetition {index + 1}")
                    h.update(actual)
            digest.append(h.hexdigest())
        if rendered.read(1):
            raise ValueError("extra Helios readback")
    return digest


def native_png(data, path, width, height):
    """Match the C++ linear float-to-byte conversion on all four channels."""
    import numpy as np
    from PIL import Image

    values = np.frombuffer(data, dtype="<f4").reshape(height, width, 4).astype(np.float64)
    values[~np.isfinite(values)] = 0
    np.clip(values, 0, 1, out=values)
    values *= 255
    values += 0.5
    Image.fromarray(values.astype(np.uint8)).save(path, format="PNG", compress_level=4)


def pixels(path, width, height):
    from PIL import Image

    with Image.open(path) as image:
        if image.format != "PNG" or image.mode != "RGBA" or image.size != (width, height):
            raise ValueError(f"unexpected Helios PNG layout in {path}")
        return image.tobytes()


def compare_frames(raw, output, repeat, folder, *, width=1920, height=1080):
    """Check the complete raw buffers before comparing decoded pixels from the C++ PNGs."""
    size = width * height * 4 * 4
    if raw.stat().st_size != size * 2 or repeat < 1:
        raise ValueError("expected two complete Helios RGBA32F planes and a positive repeat count")
    digests = compare_repeats(raw, output, repeat)
    files = {(index, layer): output.parent / f"frame_{index:04d}_layer{layer}.png"
             for index in range(repeat) for layer in (0, 1)}
    if set(output.parent.glob("frame_*.png")) != set(files.values()):
        raise ValueError("missing or extra Helios PNG output")
    folder.mkdir()
    previews = []
    with raw.open("rb") as source:
        for layer, binding in enumerate((1, 5)):
            reference = folder / f"native_layer{layer}.png"
            native_png(source.read(size), reference, width, height)
            expected = pixels(reference, width, height)
            hashes = []
            for index in range(repeat):
                png = files[index, layer]
                if pixels(png, width, height) != expected:
                    raise ValueError(f"Helios layer {layer} PNG differs at repetition {index + 1}")
                hashes.append(cpp_ray._digest(png))
            previews.append(dict(layer=layer, binding=binding, native_png_sha256=cpp_ray._digest(reference),
                                 pixels_sha256=hashlib.sha256(expected).hexdigest(),
                                 repeat_png_sha256=hashes, differing_pixels=[0] * repeat))
    return digests, previews


def verify(source, folder, raw, frame, timeout, repeat):
    trace = folder / f"frame-{frame}.pvrcbn"
    with trace.with_suffix(".log").open("wb") as log:
        subprocess.run([ROOT / "MTKCarbon", "trim", source, "--frame", str(frame),
                        "--timeout", str(timeout), "--reference-raw", raw, "-o", trace],
                       stdout=log, check=True, timeout=timeout)
    return verify_project(source, folder, trace, raw, frame, timeout, repeat)


def verify_project(source, folder, trace, raw, frame, timeout, repeat):
    trim = json.loads(trace.with_suffix(".json").read_text())
    if trim["source"]["frame_index"] != frame or trim["source"]["sha256"] != cpp_ray._digest(source):
        raise ValueError("unexpected Helios trim source")
    project = folder / f"cpp-{frame}"
    project.mkdir()
    info = cpp_ray.export(trace, project, timeout, reference=raw)
    info.update(profile="helios", frame=frame, verified=False, output="frame.bin")
    cpp_export.build_files(project, info)
    if not (project / "init.cpp").is_file() or "traceRays(" not in (project / "roi.cpp").read_text():
        raise ValueError("expected Helios initialization and editable ROI in separate files")
    cpp_export.verify(trace, project, info, timeout, repeat=repeat)
    digest, previews = compare_frames(raw, project / info["output"], repeat, folder / f"png-{frame}")
    if (not info["verified"] or info["verified_repeats"] != repeat
            or info["repeat_sha256"] != digest or digest != [info["sha256"]] * repeat):
        raise ValueError("Helios output verification incomplete")
    (project / "frame.json").write_text(json.dumps(info, indent=2) + "\n")
    subprocess.run(["make", "-s", "clean"], cwd=project, check=True)
    return dict(sample=source.name, frame=frame, source_sha256=trim["source"]["sha256"],
                trim_sha256=trim["output"]["sha256"], native_sha256=info["sha256"],
                cpp_sha256=digest[-1], repeat_sha256=digest, bytes=info["bytes"], format=info["format"],
                width=info["width"], height=info["height"], planes=info["planes"], png=previews, passed=True)


def run(args):
    folder = args.scratch.resolve()
    source = args.source.resolve(strict=True)
    folder.mkdir(parents=True)
    results = []
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        work = Path(tmp)
        samples, mode = reference(source, work, args.timeout, args.dense)
        with samples.open("rb") as frames:
            for frame in FRAMES:
                raw = work / "frame.raw"
                raw.write_bytes(frames.read(SIZE))
                print(f"Helios frame {frame} trim and C++ export", flush=True)
                row = verify(source, folder, raw, frame, args.timeout, args.repeat)
                row["source_mode"] = mode
                results.append(row)
                (folder / "results.json").write_text(json.dumps(results, indent=2) + "\n")
                print(f"Helios frame {frame} passed {row['cpp_sha256']}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--dense", action="store_true")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=5400)
    options = parser.parse_args()
    if not 1 <= options.repeat <= 1000 or options.timeout < 1:
        parser.error("require a repeat count in 1..1000 and positive timeout")
    run(options)
