#!/usr/bin/env python3
"""Check real GLES 3.1 compute readbacks in both directions.

Pass the same five arguments as gles_suite.py, with a new output directory.
The single-invocation test also checks two modified copies of the PVR trace.
With --extended, also check shared variables and indirect dispatch on llvmpipe.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from gles_suite import DIMS, LIMIT, MTK, REVISION, execute, qpa

COMPUTE = "dEQP-GLES31.functional.compute."
BASIC = COMPUTE + "basic."
TARGETS = {"90d2": "SSBO", "92c0": "atomic_counter", "8d99": "RGBA32UI"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def observe(env, proxy, output):
    return dict(
        env,
        LD_LIBRARY_PATH=f"{proxy}:{env.get('LD_LIBRARY_PATH', '')}",
        LD_PRELOAD=str(proxy / "libEGL.so"),
        WATCH_SSBO=str(output),
    )


def layouts(log):
    return [
        (TARGETS[tag], int(size))
        for tag, size in re.findall(r"readback ([0-9a-f]{4}) ([0-9]+)", log)
    ]


def verify(args, proxy, case, cases, reads, *, name=None, storage_alignment=None):
    work = args.out / (name or ("single" if cases == 1 else "suite"))
    work.mkdir()
    exe = args.suite / "gles31/deqp-gles31"
    for folder in ("gles2", "gles3", "gles31"):
        data = exe.parent / folder
        if data.is_dir():
            (work / folder).symlink_to(data)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("MTK_", "MESA_", "PVRCARBON_", "LD_PRELOAD", "WATCH_SSBO"))
    }
    env.update(
        EGL_PLATFORM="surfaceless",
        LIBGL_ALWAYS_SOFTWARE="1",
        LP_NUM_THREADS="1",
        MTK_GLES_EGL=str(args.egl),
        MESA_GLES_VERSION_OVERRIDE="3.1",
        MESA_EXTENSION_OVERRIDE=LIMIT,
    )
    libs = env.get("LD_LIBRARY_PATH", "")
    trace = work / "pvr.pvrcbn"
    ours = work / "mtk.pvrcbn"
    opts = ["--profile", "gles", "--frames", str(reads)]

    def application(label, profile, prefix=()):
        print(case, label, flush=True)
        log = execute(
            work,
            label,
            [*prefix, exe, "--deqp-case=" + case, "--deqp-log-filename=" + label + ".qpa", *DIMS],
            profile,
        )
        passed = qpa(work / (label + ".qpa"), cases)
        if not all(value == "Pass" for value in passed.values()):
            raise ValueError(f"{label} did not pass every selected case")
        return passed, log

    native, log = application("native", observe(env, proxy, work / "native.bin"))
    reference = (work / "native.bin").read_bytes()
    shape = layouts(log)
    if len(shape) != reads or sum(size for _, size in shape) != len(reference):
        raise ValueError("native readback count or byte size mismatch")

    capture_settings = {}
    if storage_alignment:
        # Carbon overrides GL_SHADER_STORAGE_BUFFER_OFFSET_ALIGNMENT to 256
        # by default. The indirect tests map the complete result array, padding
        # included, so retain Mesa llvmpipe's actual layout during capture.
        capture_settings["PVRCARBON_align_storage_buffer"] = str(storage_alignment)
    captured, _ = application(
        "capture",
        dict(
            env,
            PVRCARBON_host_library_egl=str(args.egl),
            PVRCARBON_host_library_glesv2=str(args.gles),
            LD_LIBRARY_PATH=f"{args.pvr}/Recorder/GLES/Linux_x86_64:{libs}",
            PVRCARBON_filename=str(trace),
            PVRCARBON_frame_grab_enable="false",
            PVRCARBON_compress_bundle="none",
            **capture_settings,
        ),
    )
    if captured != native:
        raise ValueError("PVR recording results differ")

    def replay(label, recording, expected, vendor=False):
        print(case, label, flush=True)
        output = work / (label + ".bin")
        if vendor:
            player = args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer"
            text = execute(
                work, label, [player, "--offscreen", recording], observe(env, proxy, output)
            )
            if (
                "File loading has finished (0 errors, 0 warnings)" not in text
                or "PVRCarbon|WARNING:" in text
                or "PVRCarbon|Finished" not in text
                or layouts(text) != shape
            ):
                raise ValueError(f"{label} playback diagnostics or readback sequence mismatch")
        else:
            execute(work, label, [MTK, "play", recording, *opts, "-o", output], env)
        raw = output.read_bytes()
        if raw != expected:
            raise ValueError(f"unexpected {label} output")
        return digest(raw)

    hashes = {"native": digest(reference)}
    hashes["pvr_to_mtk"] = replay("pvr_to_mtk", trace, reference)
    hashes["pvr_to_pvr"] = replay("pvr_to_pvr", trace, reference, True)
    live = work / "mtk_live.bin"
    recorded, _ = application(
        "mtk_record", env, [MTK, "record", *opts, "--rgba", live, "-o", ours, "--"]
    )
    if recorded != native or live.read_bytes() != reference:
        raise ValueError("MTK recording results differ")
    hashes["mtk_live"] = digest(live.read_bytes())
    hashes["mtk_to_mtk"] = replay("mtk_to_mtk", ours, reference)
    hashes["mtk_to_pvr"] = replay("mtk_to_pvr", ours, reference, True)
    report = {
        "case_filter": case,
        "dEQP_cases": list(native),
        "passed": cases,
        "bytes": len(reference),
        "sha256": hashes,
        "different_bits": 0,
        "readbacks": dict(Counter(k for k, _ in shape)),
    }
    report.update(capture_settings)
    offset = 0
    report["ordered_outputs"] = []
    for kind, size in shape:
        report["ordered_outputs"].append(
            {"format": kind, "bytes": size, "sha256": digest(reference[offset : offset + size])}
        )
        offset += size
    if cases == 1:
        # This shader writes the bitwise inverse of each input word. The
        # original trace includes both host writes and mapped GPU return bytes.
        member = "0.calls.pvrcbn.part"
        with ZipFile(trace) as bundle:
            if bundle.namelist() != [member]:
                raise ValueError("expected a single calls member")
            calls = bundle.read(member)
        for label, pattern in (
            ("alter_return", reference),
            ("alter_input", bytes(x ^ 255 for x in reference)),
        ):
            if calls.count(pattern) != 1:
                raise ValueError("mapping payload is not unique")
            changed = bytearray(calls)
            changed[calls.index(pattern)] ^= 1
            modified = work / (label + ".pvrcbn")
            with ZipFile(modified, "x") as altered:
                altered.writestr(member, changed)
            expected = bytearray(reference)
            if label == "alter_input":
                expected[0] ^= 1
            report[label + "_sha256"] = replay(label, modified, expected)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("pvr", "suite", "egl", "gles", "out"):
        parser.add_argument(key, type=lambda v: Path(v).resolve())
    parser.add_argument(
        "--extended",
        action="store_true",
        help="include shared_var and indirect_dispatch (Mesa llvmpipe, 16-byte SSBO alignment)",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    proxy = args.out / "proxy"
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
    report = {"revision": REVISION, "GLES": "3.1", "MESA_EXTENSION_OVERRIDE": LIMIT}
    report["control"] = verify(args, proxy, BASIC + "copy_ssbo_single_invocation", 1, 1)
    report["suite"] = verify(args, proxy, BASIC + "*", 41, 48)
    if args.extended:
        for name, count, alignment in [("shared_var", 136, None), ("indirect_dispatch", 18, 16)]:
            report[name] = verify(
                args,
                proxy,
                COMPUTE + name + ".*",
                count,
                count,
                name=name,
                storage_alignment=alignment,
            )
    (args.out / "gles-ssbo.json").write_text(json.dumps(report, indent=2) + "\n")
    for group in ("suite", "shared_var", "indirect_dispatch"):
        if group in report:
            values = report[group]
            print(values["case_filter"], values["passed"], values["readbacks"], values["sha256"])


if __name__ == "__main__":
    main()
