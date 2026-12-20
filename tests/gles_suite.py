#!/usr/bin/env python3
"""Cross-check pinned surfaceless dEQP GLES pbuffer workloads on Mesa."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
MTK = ROOT / "MTKCarbon"
REVISION = "5a753600d05655bbd0284675ef50f7ed062106a7"
DIMS = ["--deqp-surface-type=pbuffer", "--deqp-surface-width=160", "--deqp-surface-height=90",
        "--deqp-gl-config-name=rgba8888d24s8"]
SIZE = 160 * 90 * 4
# Disable optional extension resets unsupported by PVRCarbonPlayer 2026 R2.
# The bounding box tests explicitly require those commands and use stock Mesa.
LIMIT = ("-GL_OES_draw_buffers_indexed -GL_EXT_draw_buffers_indexed "
         "-GL_EXT_primitive_bounding_box -GL_OES_primitive_bounding_box")
GROUPS = {
    "gles2": (2, "color_clear.*", 19, 278),
    "gles3": (3, "color_clear.*", 19, 278),
    "gles31": (31, "primitive_bounding_box.clear.*clear", 3, 6),
    "compute": (31, "compute.basic.*", 41, 0),
}


def execute(work, label, command, env):
    log = work / f"{label}.log"
    with log.open("wb") as stream:
        process = subprocess.run(command, cwd=work, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, timeout=240)
    text = log.read_text(errors="replace")
    error = next((s for s in text.splitlines() if "PVRCarbon|ERROR:" in s), "")
    if process.returncode or error:
        raise ValueError(f"{label} exit {process.returncode}: {error or text[-320:]}")
    return text


def qpa(path, count):
    text = path.read_text(errors="replace")
    if f"#sessionInfo releaseName {REVISION}" not in text:
        raise ValueError("unexpected dEQP build")
    names = re.findall(r'CasePath="([^"]+)"', text)
    statuses = re.findall(r'<Result StatusCode="([^"]+)"', text)
    if len(names) != count or len(statuses) != count or len(set(names)) != count:
        raise ValueError(f"{path.name} did not complete exactly {count} cases")
    return dict(zip(names, statuses))


def observer(work, label, env):
    layer = ROOT / "native/libgles.so"
    proxy = work / (label + "-egl")
    proxy.mkdir()
    for lib in ("libEGL.so", "libEGL.so.1"):
        (proxy / lib).symlink_to(layer)
    return dict(env, MTK_GLES_EGL=env["MTK_GLES_EGL"], LD_PRELOAD=str(layer),
                LD_LIBRARY_PATH=f"{proxy}:{env.get('LD_LIBRARY_PATH', '')}",
                MTK_GLES_RGBA=str(work / (label + ".rgba")))


def compare(work, frames):
    hashes = {}
    aggregate = {}
    for label in ("native", "mtk_play", "mtk_live", "pvr_play"):
        raw = (work / (label + ".rgba")).read_bytes()
        if len(raw) != frames * SIZE:
            raise ValueError(f"{label} expected {frames} RGBA8 images, received {len(raw)} bytes")
        if label == "native":
            baseline = raw
        hashes[label] = [hashlib.sha256(raw[start:start+SIZE]).hexdigest()
                         for start in range(0, len(raw), SIZE)]
        aggregate[label] = dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
                                byte_equal_to_native=raw == baseline,
                                distinct_images=len(set(hashes[label])))
    return aggregate, [dict(index=i, **{s: h[i] for s, h in hashes.items()}) for i in range(frames)]


def group(args, key, row):
    version, suffix, count, frames = GROUPS[key]
    work = args.out / key
    work.mkdir()
    suite = args.suite / f"gles{version}"
    exe = suite / f"deqp-gles{version}"
    for n in (2, 3, 31):
        data = suite / f"gles{n}"
        if data.is_dir():
            (work / data.name).symlink_to(data, target_is_directory=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith((
        "MTK_", "PVRCARBON_", "MESA_EXTENSION_OVERRIDE", "MESA_GLES_VERSION_OVERRIDE", "LD_PRELOAD"))}
    env.update(EGL_PLATFORM="surfaceless", LIBGL_ALWAYS_SOFTWARE="1", LP_NUM_THREADS="1",
               MTK_GLES_EGL=str(args.egl))
    if key != "gles31":
        env["MESA_EXTENSION_OVERRIDE"] = LIMIT
    if key == "compute":
        env["MESA_GLES_VERSION_OVERRIDE"] = "3.1"
    case = f"dEQP-GLES{version}.functional.{suffix}"
    row.update(case_filter=case, binary_sha256=hashlib.sha256(exe.read_bytes()).hexdigest(),
               environment={k: v for k, v in env.items() if k.startswith("MESA_")},
               expected_cases=count, expected_images=frames)

    def command(label):
        return [exe, "--deqp-case=" + case, "--deqp-log-filename=" + label + ".qpa", *DIMS]

    execute(work, "native", command("native"), observer(work, "native", env) if frames else env)
    native = qpa(work / "native.qpa", count)
    row.update(native=native, native_results=dict(Counter(native.values())))
    if any(v != "Pass" for v in native.values()):
        raise ValueError("some selected dEQP cases did not pass natively")

    pvr = args.pvr
    trace = work / "pvr.pvrcbn"
    capture_env = dict(env, PVRCARBON_host_library_egl=str(args.egl),
                       PVRCARBON_host_library_glesv2=str(args.gles),
                       LD_LIBRARY_PATH=f"{pvr}/Recorder/GLES/Linux_x86_64:{env.get('LD_LIBRARY_PATH', '')}",
                       PVRCARBON_filename=str(trace), PVRCARBON_frame_grab_enable="false",
                       PVRCARBON_compress_bundle="none")
    execute(work, "pvr_record", command("pvr_record"), capture_env)
    if qpa(work / "pvr_record.qpa", count) != native:
        raise ValueError("dEQP results changed during PVRCarbon recording")
    row["pvr_record_cases"] = count
    execute(work, "pvr_export", [pvr / "CLI/Linux_x86_64/PVRCarbonToTxt", "--single-line",
                                 "--export-arguments=0", "-o=pvr.txt", trace], env)
    with (work / "pvr.txt").open(errors="replace") as transcript:
        calls = Counter(m[1] for line in transcript if
                        (m := re.search(r"\b(glDispatchCompute|glReadPixels|glClear)\b", line)))
    row["pvr_calls"] = calls
    vendor = [pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen"]
    try:
        log = execute(work, "pvr_self", [*vendor, trace], env)
        if "File loading has finished (0 errors" not in log:
            raise ValueError("PVRCarbonPlayer did not confirm loading")
        row["vendor_self_play"] = "loaded"
    except ValueError as exc:
        row["vendor_self_play"] = str(exc)
    if not frames:
        if row["vendor_self_play"] != "loaded" or not calls["glDispatchCompute"]:
            raise ValueError("compute vendor control failed")
        row["status"] = "native_and_vendor_control_only"
        return
    if calls["glReadPixels"] != frames:
        raise ValueError("unexpected original readback count")
    opts = ["--profile", "gles", "--frames", str(frames)]
    execute(work, "mtk_play", [MTK, "play", *opts, "-o", "mtk_play.rgba", trace], env)
    ours = work / "mtk.pvrcbn"
    execute(work, "mtk_live", [MTK, "record", *opts, "--rgba", "mtk_live.rgba", "-o", ours,
                               "--", *command("mtk_live")], env)
    if qpa(work / "mtk_live.qpa", count) != native:
        raise ValueError("dEQP results changed during MTKCarbon recording")
    row["mtk_record_cases"] = count
    # The player can otherwise choose RGB10_A2 even for an RGBA8 request.
    playback = observer(work, "pvr_play", env)
    playback["MTK_GLES_RGBA8"] = "1"
    text = execute(work, "pvr_play", [*vendor, ours], playback)
    if "File loading has finished (0 errors" not in text:
        raise ValueError("PVRCarbonPlayer did not confirm loading")
    aggregate, hashes = compare(work, frames)
    row.update(streams=aggregate, image_sha256=hashes)
    if not all(info["byte_equal_to_native"] for info in aggregate.values()):
        raise ValueError("GLES readback mismatch")
    row["status"] = "both_directions_matched"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pvr", "suite", "egl", "gles", "out"):
        parser.add_argument(name, type=lambda x: Path(x).resolve())
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    report = dict(deqp_revision=REVISION, platform="Mesa software EGL surfaceless",
                  format="160x90 RGBA8, bottom row first", groups={})
    failed = False
    for key in GROUPS:
        report["groups"][key] = row = {}
        try:
            group(args, key, row)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            failed = True
            row.update(status="failed", diagnostic=str(exc))
        print(key, row["status"], row.get("diagnostic", ""), flush=True)
        (args.out / "gles-suite.json").write_text(json.dumps(report, indent=2) + "\n")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
