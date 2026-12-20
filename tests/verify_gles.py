"""Verify six pairs of GLES archives using the published native per-readback hashes."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import gles_suite as images
import gles_ssbo as buffers


def check(path, layout):
    with path.open("rb") as f:
        for i, (size, digest) in enumerate(layout):
            raw = f.read(size)
            if len(raw) != size or sha256(raw).hexdigest() != digest:
                raise ValueError(f"{path} mismatch at readback {i}")
        if f.read(1):
            raise ValueError("extra bytes at end of stream")


def verify(args, work):
    proxy = work / "proxy"
    if args.pvr:
        proxy.mkdir()
        subprocess.run(
            [
                os.getenv("CC", "cc"),
                "-O2",
                "-shared",
                "-fPIC",
                "-Wl,-Bsymbolic",
                Path(__file__).with_name("ssbo.c"),
                "-o",
                proxy / "libEGL.so",
                "-ldl",
                "-Wl,--no-as-needed",
                args.egl,
                args.gles,
            ],
            check=True,
        )
        (proxy / "libGLESv2.so").symlink_to("libEGL.so")

    graphics = json.loads((images.ROOT / "reports/gles-suite.json").read_text())["groups"]
    compute = json.loads((images.ROOT / "reports/gles-ssbo.json").read_text())
    for tag in ("gles2", "gles3", "gles31", "suite", "shared_var", "indirect_dispatch"):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                (
                    "MTK_",
                    "PVRCARBON_",
                    "MESA_EXTENSION_OVERRIDE",
                    "MESA_GLES_VERSION_OVERRIDE",
                    "LD_PRELOAD",
                )
            )
        }
        env.update(EGL_PLATFORM="surfaceless", LIBGL_ALWAYS_SOFTWARE="1", LP_NUM_THREADS="1")
        if tag != "gles31":
            env["MESA_EXTENSION_OVERRIDE"] = images.LIMIT
        if tag in graphics:
            layout = [(images.SIZE, h["native"]) for h in graphics[tag]["image_sha256"]]
        else:
            env["MESA_GLES_VERSION_OVERRIDE"] = "3.1"
            layout = [(r["bytes"], r["sha256"]) for r in compute[tag]["ordered_outputs"]]
        folder = args.traces / tag
        dest = work / (tag + "-mtk.bin")
        images.execute(
            work,
            tag + "-mtk",
            [
                images.MTK,
                "play",
                folder / "pvr.pvrcbn",
                "--profile",
                "gles",
                "--frames",
                str(len(layout)),
                "-o",
                dest,
            ],
            env,
        )
        check(dest, layout)
        if args.pvr:
            label = tag + "-pvr"
            if tag in graphics:
                env.update(MTK_GLES_EGL=str(args.egl), MTK_GLES_RGBA8="1")
                dest = work / (label + ".rgba")
                vendor = images.observer(work, label, env)
            else:
                dest = work / (label + ".bin")
                vendor = buffers.observe(env, proxy, dest)
            log = images.execute(
                work,
                label,
                [args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen", folder / "mtk.pvrcbn"],
                vendor,
            )
            if "File loading has finished (0 errors" not in log or "PVRCarbon|Finished" not in log:
                raise ValueError("vendor playback failed")
            check(dest, layout)
        print(tag, len(layout), "matched", "both directions" if args.pvr else "PVR to MTK", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("traces", type=Path)
    p.add_argument("--pvr", type=Path)
    p.add_argument("--egl", type=Path, default="/usr/lib/x86_64-linux-gnu/libEGL.so.1")
    p.add_argument("--gles", type=Path, default="/usr/lib/x86_64-linux-gnu/libGLESv2.so.2")
    a = p.parse_args()
    a.traces = a.traces.resolve()
    if a.pvr:
        a.pvr = a.pvr.resolve()
        a.egl = a.egl.resolve(strict=True)
        a.gles = a.gles.resolve(strict=True)
    with TemporaryDirectory() as tmp:
        verify(a, Path(tmp))
