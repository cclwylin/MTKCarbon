#!/usr/bin/env python3
"""Verify an existing single-frame Vulkan trim and its sibling JSON with PVRCarbon.

Run on trusted files only. Set PVR to the vendor installation prefix and
VK_DRIVER_FILES to the target ICD. The output directory must be new.
"""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def metadata(source, trim):
    info = json.loads(trim.with_suffix(".json").read_text(encoding="utf-8"))
    require(info["schema_version"] == 1 and info["api"] == "Vulkan", "expected Vulkan sidecar v1")
    for key, path in (("source", source), ("output", trim)):
        entry = info[key]
        require(entry["name"] == path.name and entry["sha256"] == digest(path),
                f"{key} filename or SHA-256 differs from sidecar")
    frame, count = info["source"]["frame_index"], info["source"]["frames"]
    require(type(frame) is int and type(count) is int and count > 1 and 0 <= frame < count,
            "invalid source frame or frame count")
    require(info["source"]["draw_range"] is None and info["output"]["frame_index"] == 0,
            "expected a whole-frame trim to output frame zero")
    return info


def run(command, log, timeout):
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("PVRCARBON_", "MTK_", "VK_INSTANCE_LAYERS", "VK_LAYER_", "VK_ADD_LAYER_", "LD_PRELOAD")
    )}
    env.update(LP_NUM_THREADS="1", OMP_NUM_THREADS="1")
    with log.open("xb") as stream:
        result = subprocess.run(command, cwd=log.parent, env=env, timeout=timeout,
                                stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT)
    text = log.read_text(errors="replace")
    require(result.returncode == 0 and "File loading has finished (0 errors" in text
            and not re.search(r"\|(?:ERROR|CRITICAL):|\([1-9]\d* errors?\b", text),
            f"{command[0].name} failed, see {log}")
    return text


def csv_calls(path):
    previous = -1
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream, skipinitialspace=True):
            if not row:
                continue
            require(len(row) >= 6, f"invalid vendor CSV row in {path}")
            uid = int(row[0])
            require(uid > previous, f"repeated or unordered UID {uid} in {path}")
            previous = uid
            yield uid, int(row[1]), row[5].strip()


def verify_shader_roi(regions, calls):
    """Derive inclusive shader bounds from the vendor UID-to-command mapping."""
    frame = regions["roi"]
    require(regions.get("frame_roi") == frame, "frame_roi missing or differs from roi")
    require("shader_roi" in regions, "missing shader_roi")
    work = {uid: name for uid, name in calls.items()
            if frame["first_uid"] <= uid <= frame["last_uid"]
            and name.startswith(("vkCmdDraw", "vkCmdDispatch", "vkCmdTraceRays"))}
    draws = sum(name.startswith("vkCmdDraw") for name in work.values())
    dispatches = sum(name.startswith("vkCmdDispatch") for name in work.values())
    rays = len(work) - draws - dispatches
    require(frame["recorded_draws"] == draws and frame["recorded_dispatches"] == dispatches
            and frame.get("recorded_trace_rays", 0) == rays,
            "frame_roi shader work counts differ from vendor calls")
    shader = regions["shader_roi"]
    if not work:
        require(shader is None, "expected null shader_roi for frame without shader work")
        return
    first, last = min(work), max(work)
    expected = {
        "first_uid": first, "last_uid": last,
        "first_record": work[first], "last_record": work[last],
        # Internal records and non-shader commands between the endpoints count.
        "record_count": last - first + 1,
        "recorded_draws": draws, "recorded_dispatches": dispatches,
    }
    if rays:
        expected["recorded_trace_rays"] = rays
    require(isinstance(shader, dict), "expected shader_roi for recorded shader work")
    for key, value in expected.items():
        require(type(shader.get(key)) is type(value) and shader[key] == value,
                f"shader_roi {key} differs from vendor calls ({value})")


def _hoisted(regions):
    if "setup" not in regions:
        return False
    setup = regions["setup"]
    require(isinstance(setup, dict) and type(setup.get("hoisted")) is bool
            and "source_roi" in regions, "invalid snapshot setup metadata")
    return setup["hoisted"]


def verify_regions(regions, path, *, offscreen_rt=False):
    # CSV omits internal packets but their UIDs still occupy slots in each range.
    rows = list(csv_calls(path))
    end = regions["roi"]["last_uid"]
    delimiter = "vkQueueWaitIdle" if offscreen_rt else "vkQueuePresentKHR"
    require([(uid, f) for uid, f, name in rows if name == delimiter] == [(end, 0)],
            f"expected exactly one {delimiter}, at the end of the ROI")
    if offscreen_rt:
        require(all(name != "vkQueuePresentKHR" for _, _, name in rows), "unexpected presentation")
        shader = regions.get("shader_roi")
        require(isinstance(shader, dict) and
                [uid for uid, _, name in rows if name == "vkCmdTraceRaysKHR"] ==
                [shader.get("first_uid")], "expected exactly one trace in the shader ROI")
    require(rows[0][0] == regions["init"]["first_uid"]
            and rows[-1][0] == regions["teardown"]["last_uid"], "incomplete output UID coverage")
    idle_calls = {"queue_wait_idle_count": "vkQueueWaitIdle",
                  "device_wait_idle_count": "vkDeviceWaitIdle"}
    hoisted = _hoisted(regions)
    previous = rows[0][0] - 1
    for label in ("init", "roi", "teardown"):
        region = regions[label]
        start, end = region["first_uid"], region["last_uid"]
        require(previous + 1 == start <= end and region["record_count"] == end - start + 1,
                f"{label} UID gap, overlap or wrong record count")
        previous = end
        calls = {uid: name for uid, _, name in rows if start <= uid <= end}
        for uid, key in ((start, "first_record"), (end, "last_record")):
            expected = region[key]
            require(calls.get(uid) == (expected if expected.startswith("vk") else None),
                    f"{label} {key} mismatch at UID {uid}")
        submits = [uid for uid, name in calls.items()
                   if name in {"vkQueueSubmit", "vkQueueSubmit2", "vkQueueSubmit2KHR"}]
        counts = {
            "api_call_count": len(calls),
            "recorded_draws": sum(n.startswith("vkCmdDraw") for n in calls.values()),
            "recorded_dispatches": sum(n.startswith("vkCmdDispatch") for n in calls.values()),
            "submit_count": len(submits),
            "first_submit_uid": submits[0] if submits else None,
            "last_submit_uid": submits[-1] if submits else None,
        }
        if offscreen_rt:
            counts["recorded_trace_rays"] = sum(n.startswith("vkCmdTraceRays") for n in calls.values())
        for key, name in idle_calls.items():
            if "setup" in regions or key in region:
                actual = sum(n == name for n in calls.values())
                require(type(region.get(key)) is int and region[key] == actual,
                        f"{label} {key} differs from CSV ({actual})")
                if label == "roi" and hoisted:
                    require(not actual, f"unexpected {name} in hoisted ROI")
        for key, value in counts.items():
            require(region[key] == value, f"{label} {key} differs from CSV ({value})")
        if label == "roi":
            require(regions["roi_submit_uids"] == submits, "ROI submit UIDs differ from CSV")
            # Older v1 sidecars predate both explicit ROI fields.
            if "setup" in regions or "frame_roi" in regions or "shader_roi" in regions:
                verify_shader_roi(regions, calls)
    return len(rows)


def verify_source_roi(regions, frame, source_csv, output_csv):
    """Count matched source APIs, including a verified acquire moved to Init."""
    source, roi = regions["source_roi"], regions["roi"]
    first, last = source["first_uid"], source["last_uid"]
    start, end = roi["first_uid"], roi["last_uid"]
    original = {uid: name for uid, f, name in csv_calls(source_csv) if f == frame}
    require(original and first <= min(original) and max(original) == last
            and original[last] == "vkQueuePresentKHR", "source ROI bounds differ from CSV")
    rows = list(csv_calls(output_csv))
    output = {uid: name for uid, _, name in rows if start <= uid <= end}
    span = last - first + 1
    require(roi["record_count"] == end - start + 1 and output.get(end) == "vkQueuePresentKHR",
            "invalid output ROI bounds")
    if not _hoisted(regions):
        # Legacy and fallback trims keep the setup packets hidden in the source CSV.
        # Each visible call must retain its original relative UID.
        require(span == roi["record_count"], "ROI packet span changed")
        require(all(output.get(start + uid - first) == name for uid, name in original.items()),
                "source ROI calls differ from output")
        return len(original)

    setup = regions["setup"]
    moved, relocated = setup.get("moved_records"), setup.get("acquire_in_init")
    require(type(moved) is int and 0 <= moved <= span - len(original)
            and type(relocated) is bool, "invalid moved_records or acquire_in_init")
    require(span - moved - int(relocated) == roi["record_count"], "hoisted ROI packet span changed")
    acquire = "vkAcquireNextImageKHR"
    visible = list(original.values())
    acquires = [uid for uid, _, name in rows if name == acquire]
    expected = regions["init"] if relocated else roi
    require(visible.count(acquire) == 1 and len(acquires) == 1
            and expected["first_uid"] <= acquires[0] <= expected["last_uid"],
            "unexpected acquire count or placement")
    if relocated:
        visible.remove(acquire)
    require(visible == list(output.values()), "hoisted source ROI API order differs from output")
    return len(original)


def replay(args, label, trace, frame):
    png = args.out / f"{label}_{frame}.png"
    log = args.out / f"{label}-player.log"
    command = [
        args.pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
        "--offscreen", "--preserve-alpha", "--print-frames", "--capture-frames-format=png",
        f"--capture-frames={frame}", f"--capture-frames-path={args.out}",
        f"--capture-frames-filename-template={label}_%frame",
    ]
    if label == "source":
        command.append(f"--exit-after-frame={frame}")
    text = run([*command, trace], log, args.timeout)
    require("PVRCarbon|Finished" in text and "Successfully saved screengrab:" in text
            and f"PVRCarbon|Playing back frame {frame}" in text.splitlines() and png.is_file(),
            f"missing or incomplete frame capture, see {log}")
    driver = re.search(r"Playback driverVersion '([^']+)'", text)
    return png, text.count("|WARNING:"), driver.group(1) if driver else None


def image(path):
    from PIL import Image

    with Image.open(path) as im:
        require(im.format == "PNG" and im.mode == "RGBA", f"{path} is not an RGBA PNG")
        pixels = im.tobytes()
        return pixels, {"file": path.name, "dimensions": list(im.size), "png_sha256": digest(path),
                        "rgba8_sha256": hashlib.sha256(pixels).hexdigest()}


def compare(source, trim):
    a, original = image(source)
    b, output = image(trim)
    require(original["dimensions"] == output["dimensions"], "different image dimensions")
    delta = bytes(x ^ y for x, y in zip(a, b, strict=True))
    return {
        "source_png": original,
        "trim_png": output,
        "png_files_byte_identical": original["png_sha256"] == output["png_sha256"],
        "rgba8_bytes": len(a),
        "different_bytes": len(delta) - delta.count(0),
        "different_alpha_bytes": len(delta) // 4 - delta[3::4].count(0),
        "different_pixels": sum(bool(v) for v in memoryview(delta).cast("I")),
        "different_bits": sum(v.bit_count() for v in delta),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "trim", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--pvr", type=Path, default=os.getenv("PVR"))
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per vendor process")
    args = parser.parse_args()
    if not args.pvr or args.timeout <= 0:
        parser.error("set PVR or pass --pvr, and use a positive timeout")
    args.pvr = args.pvr.resolve(strict=True)
    args.source, args.trim = args.source.absolute(), args.trim.absolute()
    args.out = args.out.absolute()
    info = metadata(args.source, args.trim)
    args.out.mkdir(parents=True)
    for label, path in (("source-calls", args.source), ("calls", args.trim)):
        run([args.pvr / "CLI/Linux_x86_64/PVRCarbonToTxt", "--format=csv", "--export-arguments=0",
             f"-o={args.out / (label + '.csv')}", path], args.out / (label + ".log"), args.timeout)
    source_csv = args.out / "source-calls.csv"
    frames = [f for _, f, n in csv_calls(source_csv) if n == "vkQueuePresentKHR"]
    require(frames == list(range(len(frames))) and len(frames) == info["source"]["frames"],
            "source presents differ from sidecar")
    count = verify_regions(info["regions"], args.out / "calls.csv")
    frame = info["source"]["frame_index"]
    checked = {"matched": True, "api_calls": count, "regions": info["regions"]}
    if "source_roi" in info["regions"]:
        checked["source_roi_api_calls_matched"] = verify_source_roi(
            info["regions"], frame, source_csv, args.out / "calls.csv")
    with ThreadPoolExecutor(max_workers=2) as pool:
        source = pool.submit(replay, args, "source", args.source, frame)
        trim = pool.submit(replay, args, "trim", args.trim, 0)
        original, source_warnings, source_driver = source.result()
        output, trim_warnings, trim_driver = trim.result()
    require(source_driver == trim_driver, "vendor playback drivers differ")
    comparison = compare(original, output)
    passed = (comparison["different_bytes"] == 0
              and comparison["trim_png"]["rgba8_sha256"] == info["output"]["rgba8_sha256"])
    report = {
        "passed": passed,
        "source": info["source"], "output": info["output"],
        "vendor_uid_check": checked,
        "playback_driver_version": source_driver,
        "player_warnings": {"source": source_warnings, "trim": trim_warnings},
        "comparison": comparison,
    }
    result = args.out / "comparison.json"
    result.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    require(passed, f"RGBA8 pixels or sidecar hash differ, see {result}")
    print(f"Verified source frame {frame}, output frame 0 and {count} API calls. See {result}")


if __name__ == "__main__":
    main()
