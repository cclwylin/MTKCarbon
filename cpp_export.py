"""Publish a standalone, editable C++17 project for a trusted single frame."""

import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import bundle
import reader

ROOT = Path(__file__).resolve().parent
PROFILES = ("auto", "full", "gles", "helios", "invitro", "aster", "triangle", "renderheadless", "transfer", "compute", "clear")


def register(subs):
    parser = subs.add_parser("export-cpp", aliases=["cpp"], help="export one frame as editable C++17")
    parser.add_argument("input", type=Path, help="trusted single-frame .pvrcbn")
    parser.add_argument("-o", "--output", type=Path, required=True, help="new project directory")
    parser.add_argument("--profile", choices=PROFILES, default="auto")
    parser.add_argument("--frame", type=int, help="select a zero-based frame using trim before export")
    parser.add_argument("--verify", action="store_true", help="build and compare output with MTKCarbon replay")
    parser.add_argument("--repeat", type=int, default=1, help="verify N consecutive ROI calls using the same initialization")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per external command")
    parser.set_defaults(func=execute)


def sidecar(trace):
    """Use only the region map bound to this exact trim output."""
    path = trace.with_suffix(".json")
    if not path.is_file():
        return None
    meta = json.loads(path.read_text())
    if not isinstance(meta, dict) or "regions" not in meta:
        return None
    if meta.get("schema_version") != 1 or meta["output"]["sha256"] != digest([trace])[1]:
        raise ValueError("trim sidecar does not match the input capture")
    return meta


def detect(trace):
    first_part = next(bundle.read_parts(trace, max_calls=512 << 20), None)
    if not first_part:
        raise ValueError("missing calls part")
    part = first_part[1]
    meta, spans = reader.blocks(part, gles=True)
    first = reader.u32(part, spans[0][0])
    if first >> 24 in (1, 2):
        return "gles"
    if first == 0x04020007 and meta["process"] == "renderheadless":
        return "renderheadless"
    if first == 0x04020007 and meta["process"] == "helios":
        return "helios"
    if first == 0x04020007 and meta["process"] in ("trace-carbon", "invitro"):
        return "invitro"
    if first == 0x04020007 and meta["process"] == "python":
        import aster_trim

        if aster_trim.matches_source(trace):
            return "aster"
    if first in (5, 0x04020007):
        return "full"
    return reader.compact_profile(part)


def generate(trace, profile, project, timeout):
    if profile == "helios":
        import cpp_ray

        return cpp_ray.export(trace, project, timeout)
    if profile in ("invitro", "aster"):
        import benchmark_stream
        import cpp_full

        return cpp_full.export(trace, project, timeout, buffer_size=benchmark_stream.HD_RGBA8_BYTES)
    if profile == "full":
        import cpp_full

        return cpp_full.export(trace, project, timeout)
    if profile == "gles":
        import cpp_gles

        return cpp_gles.export(trace, project)
    import cpp_compact

    return cpp_compact.export(trace, profile, project, timeout=timeout)


def build_files(project, info):
    main = (ROOT / "cpp_templates/main.cpp.in").read_text()
    layer = info.get("readback") in ("present", "linear", "buffer")
    libs = "-lEGL -lGLESv2" if info["profile"] == "gles" else "-lvulkan"
    capture = """
librgba.so: capture.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 -DMTK_CPP_REPEAT -fPIC -shared -Wl,-Bsymbolic $< $(LDFLAGS) -o $@
""" if layer else ""
    preview = instructions = code = readback = save = ""
    if info["format"] in ("RGBA8", "RGBA32F"):
        floating = info["format"] == "RGBA32F"
        w, h = info["width"], info["height"]
        if w < 1 or h < 1 or info["bytes"] != w * h * (32 if floating else 4):
            raise ValueError("invalid PNG frame dimensions")
        libs += " -lz"
        code = (ROOT / "cpp_templates/png.cpp.in").read_text()
        code = (code.replace("@WIDTH@", str(w)).replace("@HEIGHT@", str(h))
                .replace("@FLOAT@", str(floating).lower()).replace("@BYTES@", str(info["bytes"]))
                .replace("@FLIP@", str(info.get("row_order") == "bottom-up").lower()))
        readback = "\n    Readback pixels;"
        save = """
        pixels.checkSize();
        for (unsigned layer = 0; layer < (floatPlanes ? 2u : 1u); ++layer)
            savePNG(pixels.raw, frame, layer);
        if (std::fwrite(pixels.raw.data(), 1, pixels.raw.size(), stdout) != pixels.raw.size()
            || std::fflush(stdout)) throw std::runtime_error("raw output failed");
        pixels.reset();"""
        first = "frame_0000_layer0.png" if floating else "frame_0000.png"
        preview = f"""
.PHONY: preview
preview: run
	cp {first} frame.png
"""
        instructions = f"""

Install zlib development headers. Each iteration also saves a PNG starting at
`{first}`. The number is the zero-based iteration. Run `make preview` to
copy the first PNG to `frame.png`."""
        if floating:
            instructions += """
Each plane gets a separate preview. Float channels are clamped to [0, 1]
and rounded to 8 bits, with nonfinite values shown as zero. Use the raw
readback to compare all original float bits."""
    (project / "main.cpp").write_text(main.replace("@PNG_CODE@", code)
                                      .replace("@READBACK@", readback).replace("@SAVE@", save))
    if layer:
        instructions += """

Edit the draw and state calls in `init.cpp` and `roi.cpp`. The typed helpers in `commands.cpp`
read complex arguments at explicit byte offsets in `parameters.bin`. Keep
external uploads in their original order in `uploads.bin`. Replace extracted
`shader_*.spv` modules with compatible SPIR-V if desired. This project includes
its own readback layer. Keep its manifest and shared library next to `replay`."""
    template = (ROOT / "cpp_templates/Makefile.in").read_text()
    (project / "Makefile").write_text(template.replace("@OUTPUT@", info["output"])
                                      .replace("@OBJECT@", " commands.o" if layer else "")
                                      .replace("@LAYER@", " librgba.so" if layer else "")
                                      .replace("@LIBS@", libs).replace("@CAPTURE@", capture)
                                      .replace("@PREVIEW@", preview)
                                      .replace("@PNG@", " frame.png frame_[0-9][0-9][0-9][0-9].png frame_[0-9][0-9][0-9][0-9]_layer[01].png" if preview else ""))
    layout = "Raw bytes in buffer creation order."
    if info["format"] == "RGBA8":
        layout = f'{info["width"]} x {info["height"]} tightly packed RGBA8.'
        if info.get("row_order") == "bottom-up":
            layout += " The bottom row comes first."
    elif info["format"] == "RGBA32F":
        layout = "Two consecutive 1920 x 1080 RGBA32F planes per iteration."
    elif info["format"] == "uint32":
        layout = "Little-endian uint32 values."
    (project / "README.md").write_text(f"""# Single frame ({info['profile']})

Use Linux x86-64 with a C++17 compiler, Make, graphics headers and libraries
(`{libs}`) and a compatible driver. Keep the exported files together.
The loop in `main.cpp` calls `init()` once, then `roi()` once per iteration,
then `teardown()`. Run `make run REPEAT=3` to write three consecutive
readbacks. Each occupies {info['bytes']} bytes with the original parameters.
Edit `init.cpp` or `roi.cpp` and run `make run` here to rebuild and write `{info['output']}`.
The executable also writes the raw result to stdout. Run `make clean` to
remove the build products and output.

{layout} See `frame.json` for the original frame metadata.
After editing the frame, the original hash may no longer match.{instructions}
""")


def digest(files):
    h = hashlib.sha256()
    size = 0
    for path in files:
        with path.open("rb") as f:
            while data := f.read(1 << 20):
                h.update(data)
                size += len(data)
    return size, h.hexdigest()


def verify(trace, project, info, timeout, repeat=1):
    # Full Vulkan and GLES already replayed to establish the exact frame.
    if "sha256" not in info:
        ref = project.parent / "reference"
        subprocess.run([sys.executable, ROOT / "MTKCarbon", "play", trace, "--profile",
                        info["profile"], "-o", ref], stdout=subprocess.PIPE, check=True, timeout=timeout)
        files = sorted(ref.iterdir(), key=lambda p: int(p.stem)) if ref.is_dir() else [ref]
        size, info["sha256"] = digest(files)
        if size != info["bytes"]:
            raise ValueError("incorrect reference length")
    meta = sidecar(trace)
    if meta:
        output = meta["output"]
        for expected in (output.get("rgba8_sha256"), output.get("readback", {}).get("sha256")):
            if expected is not None and expected != info["sha256"]:
                raise ValueError("native replay differs from original source frame")
    subprocess.run(["make", "-s", "run", f"REPEAT={repeat}"], cwd=project, stdout=sys.stderr,
                   check=True, timeout=timeout)
    hashes = []
    with (project / info["output"]).open("rb") as data:
        for i in range(repeat):
            remaining = info["bytes"]
            h = hashlib.sha256()
            while remaining:
                chunk = data.read(min(remaining, 1 << 20))
                if not chunk:
                    raise ValueError(f"short C++ output at iteration {i + 1}")
                h.update(chunk)
                remaining -= len(chunk)
            hashes.append(h.hexdigest())
            if hashes[-1] != info["sha256"]:
                raise ValueError(f"C++ output mismatch at iteration {i + 1} (SHA-256 {hashes[-1]})")
        if data.read(1):
            raise ValueError("unexpected extra C++ output")
    info.update(verified_repeats=repeat, repeat_sha256=hashes)
    info["verified"] = True


def check_new(dest):
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"output already exists: {dest}")


def is_snapshot(trace):
    part = next(bundle.read_parts(trace, max_calls=512 << 20))[1]
    _, spans = reader.blocks(part, gles=True)
    return reader.u32(part, spans[0][0]) == 5


def selected_frame(args, project):
    trace = args.input.absolute()
    profile = args.profile
    # A single-frame capture should also work with --frame 0, without
    # requiring the optional tools for cutting multi-frame captures.
    if args.frame == 0:
        with trace.open("rb") as f:
            carbon = f.read(4) not in (b"GFXR", b"RDOC")
        if carbon:
            profile = detect(trace) if profile == "auto" else profile
            if (profile in ("full", "helios", "invitro", "aster") and not is_snapshot(trace)
                    and (profile == "full" or sidecar(trace))):
                import cpp_full

                try:
                    return trace, profile, generate(trace, profile, project, args.timeout)
                except cpp_full.NeedsTrim:
                    pass
            elif profile not in ("full", "gles", "helios", "invitro", "aster"):
                return trace, profile, generate(trace, profile, project, args.timeout)
    if args.frame is not None:
        single = project.parent / "frame.pvrcbn"
        subprocess.run([sys.executable, ROOT / "MTKCarbon", "trim", trace, "--frame",
                        str(args.frame), "-o", single, "--timeout", str(args.timeout)],
                       stdout=subprocess.PIPE, check=True, timeout=args.timeout)
        trace = single
    profile = detect(trace) if profile == "auto" else profile
    return trace, profile, generate(trace, profile, project, args.timeout)


def execute(args):
    dest = args.output.absolute()
    check_new(dest)
    if not 1 <= args.repeat <= 1000 or (args.repeat != 1 and not args.verify):
        raise ValueError("use --verify with a repeat count in 1..1000")
    if args.timeout < 1 or (args.frame is not None and args.frame < 0):
        raise ValueError("require a positive timeout and nonnegative frame")
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        project = Path(scratch) / "project"
        project.mkdir()
        try:
            trace, profile, info = selected_frame(args, project)
        except (IndexError, KeyError, struct.error, OverflowError) as exc:
            raise ValueError(f"invalid or unsupported frame: {exc}") from exc
        info.update(profile=profile, verified=False,
                    output="frame.rgba" if info["format"] == "RGBA8" else "frame.bin")
        if args.frame is not None:
            info["frame"] = args.frame
        build_files(project, info)
        if args.verify:
            verify(trace, project, info, args.timeout, args.repeat)
        (project / "frame.json").write_text(json.dumps(info, indent=2, allow_nan=False) + "\n")
        check_new(dest)
        project.rename(dest)
    print(json.dumps(dict(info, directory=str(args.output))))
