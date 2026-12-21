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
PROFILES = ("auto", "full", "gles", "triangle", "renderheadless", "transfer", "compute", "clear")


def register(subs):
    parser = subs.add_parser("export-cpp", aliases=["cpp"], help="export one frame as editable C++17")
    parser.add_argument("input", type=Path, help="trusted single-frame .pvrcbn")
    parser.add_argument("-o", "--output", type=Path, required=True, help="new project directory")
    parser.add_argument("--profile", choices=PROFILES, default="auto")
    parser.add_argument("--frame", type=int, help="select a zero-based frame using trim before export")
    parser.add_argument("--verify", action="store_true", help="build and compare output with MTKCarbon replay")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per external command")
    parser.set_defaults(func=execute)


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
    if first in (5, 0x04020007):
        return "full"
    return reader.compact_profile(part)


def generate(trace, profile, project, timeout):
    if profile == "full":
        import cpp_full

        return cpp_full.export(trace, project, timeout)
    if profile == "gles":
        import cpp_gles

        return cpp_gles.export(trace, project)
    import cpp_compact

    return cpp_compact.export(trace, profile, project, timeout=timeout)


def build_files(project, info):
    layer = info.get("readback") in ("present", "linear")
    libs = "-lEGL -lGLESv2" if info["profile"] == "gles" else "-lvulkan"
    capture = """
commands.o: commands.cpp $(wildcard *.hpp)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 -c $< -o $@

librgba.so: capture.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 -fPIC -shared -Wl,-Bsymbolic $< $(LDFLAGS) -o $@
""" if layer else ""
    preview = instructions = ""
    if "width" in info:
        flip = " -flip" if info.get("row_order") == "bottom-up" else ""
        preview = f"""
.PHONY: preview
preview: run
	convert -size {info['width']}x{info['height']} -depth 8 rgba:$(OUTPUT){flip} frame.png
"""
        instructions = " With ImageMagick installed, run `make preview` to write `frame.png`."
    if layer:
        instructions += """

Edit the draw and state calls in `main.cpp`. The typed helpers in `commands.cpp`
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
                                      .replace("@PNG@", " frame.png" if preview else ""))
    layout = "Raw bytes in buffer creation order."
    if "width" in info:
        layout = f'{info["width"]} x {info["height"]} tightly packed RGBA8.'
        if info.get("row_order") == "bottom-up":
            layout += " The bottom row comes first."
    elif info["format"] == "uint32":
        layout = "Little-endian uint32 values."
    (project / "README.md").write_text(f"""# Single frame ({info['profile']})

Use Linux x86-64 with a C++17 compiler, Make, graphics headers and libraries
(`{libs}`) and a compatible driver. Keep the exported files together.
Edit `main.cpp` and run `make run` here to rebuild and write `{info['output']}`.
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


def verify(trace, project, info, timeout):
    # Full Vulkan and GLES already replayed to establish the exact frame.
    if "sha256" not in info:
        ref = project.parent / "reference"
        subprocess.run([sys.executable, ROOT / "MTKCarbon", "play", trace, "--profile",
                        info["profile"], "-o", ref], stdout=subprocess.PIPE, check=True, timeout=timeout)
        files = sorted(ref.iterdir(), key=lambda p: int(p.stem)) if ref.is_dir() else [ref]
        size, info["sha256"] = digest(files)
        if size != info["bytes"]:
            raise ValueError("incorrect reference length")
    subprocess.run(["make", "-s", "run"], cwd=project, stdout=sys.stderr, check=True, timeout=timeout)
    size, actual = digest([project / info["output"]])
    if size != info["bytes"] or actual != info["sha256"]:
        raise ValueError(f"C++ output mismatch ({size} bytes, SHA-256 {actual})")
    info["verified"] = True


def check_new(dest):
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"output already exists: {dest}")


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
            if profile == "full":
                import cpp_full

                try:
                    return trace, profile, generate(trace, profile, project, args.timeout)
                except cpp_full.NeedsTrim:
                    pass
            elif profile != "gles":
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
            verify(trace, project, info, args.timeout)
        (project / "frame.json").write_text(json.dumps(info, indent=2, allow_nan=False) + "\n")
        check_new(dest)
        project.rename(dest)
    print(json.dumps(dict(info, directory=str(args.output))))
