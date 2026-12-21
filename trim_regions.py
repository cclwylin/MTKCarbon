"""Output packet ranges for a verified multi-frame to single-frame trim."""

import hashlib
import json
import os
import re
from pathlib import Path

# These private packets take UIDs even though PVRCarbonToTxt omits them.
_INTERNAL = {
    0x04020000: "physical_device_manifest",
    0x04020001: "image_requirements",
    0x04020002: "buffer_requirements",
    0x04020003: "mapped_write",
}
_SUBMITS = {"vkQueueSubmit", "vkQueueSubmit2", "vkQueueSubmit2KHR"}
_STATE = re.compile(r"\[gfxrecon\] INFO - (Loading|Finished loading) state for captured frame (\d+)")


def roi_ranges(frame, calls):
    """Use emitted UIDs, not positions in a filtered list or GPU execution order.

    The caller supplies (UID, API name) pairs from this frame only. Non-work
    packets may be omitted. They still count towards the inclusive UID span.
    """
    first = last = None
    draws = dispatches = 0
    for uid, name in calls:
        # glDrawBuffers selects attachments and does not issue a draw.
        if name.startswith(("vkCmdDraw", "glDrawArrays", "glDrawElements", "glDrawRangeElements")):
            draws += 1
        elif name.startswith(("vkCmdDispatch", "glDispatchCompute")):
            dispatches += 1
        else:
            continue
        last = (uid, name)
        if first is None:
            first = last

    shader = None
    if first is not None:
        shader = {
            "first_uid": first[0],
            "last_uid": last[0],
            "first_record": first[1],
            "last_record": last[1],
            "record_count": last[0] - first[0] + 1,
            "recorded_draws": draws,
            "recorded_dispatches": dispatches,
        }
    # Keep roi for consumers of the original v1 sidecar.
    return {"roi": frame, "frame_roi": frame, "shader_roi": shader}


def _region(calls, start, stop):
    if start == stop:
        return None
    names = calls[start:stop]
    submits = [i for i, name in enumerate(names, start) if name in _SUBMITS]
    return {
        "first_uid": start,
        "last_uid": stop - 1,
        "first_record": names[0],
        "last_record": names[-1],
        "record_count": len(names),
        "api_call_count": sum(name.startswith("vk") for name in names),
        "recorded_draws": sum(name.startswith("vkCmdDraw") for name in names),
        "recorded_dispatches": sum(name.startswith("vkCmdDispatch") for name in names),
        "submit_count": len(submits),
        "first_submit_uid": submits[0] if submits else None,
        "last_submit_uid": submits[-1] if submits else None,
    }


def vulkan(record_log, playback_log, frame):
    """Join synchronous state marker messages with packets emitted by the layer."""
    path = Path(__file__).with_name("native") / "opcodes.json"
    names = {code: name for name, code in json.loads(path.read_text()).items()}
    names.update(_INTERNAL)
    # full.write adds the instance manifest at UID 0, before the raw layer log.
    calls = ["instance_manifest"]
    markers = []
    for line in record_log.splitlines():
        if line.startswith("MTK_PACKET "):
            op = int(line[11:], 16)
            if op not in names:
                raise ValueError(f"unrecognized output packet {op:#x}")
            calls.append(names[op])
        elif match := _STATE.fullmatch(line):
            markers.append((match[1], int(match[2]), len(calls)))

    if calls[1:2] != ["vkCreateInstance"] or calls.count("vkQueuePresentKHR") != 1:
        raise ValueError("missing single-frame packet index, rebuild native/libfull.so")
    if not markers and frame == 0:
        # No earlier present or state snapshot exists for the first frame.
        start = calls.index("vkCreateDevice") + 1
        basis = "after initial vkCreateDevice (frame zero, no checkpoint)"
    elif [(name, n) for name, n, _ in markers] == [
        ("Loading", frame + 1), ("Finished loading", frame + 1)
    ]:
        start = markers[1][2]
        basis = "after GFXReconstruct state restoration"
    else:
        raise ValueError("missing or ambiguous GFXReconstruct state boundary")
    return vulkan_index(calls, start, basis, playback_log)


def vulkan_index(calls, start, basis, playback_log):
    """Validate the final packet list against the full player's record count."""
    if calls.count("vkQueuePresentKHR") != 1:
        raise ValueError("expected exactly one presentation")
    # The native replay count starts at vkCreateDevice, after initialization.
    device = calls.index("vkCreateDevice")
    count = re.findall(r"MTKCarbon: replayed (\d+) records, 1 presents\b", playback_log)
    if count != [str(len(calls) - device)] or calls[-1] != "vkDestroyInstance":
        raise ValueError("incomplete output packet index")
    present = calls.index("vkQueuePresentKHR")
    if not device < start <= present:
        raise ValueError("state boundary outside the single presented frame")
    frame = _region(calls, start, present + 1)
    return {
        "basis": basis + " through vkQueuePresentKHR inclusive",
        "init": _region(calls, 1, start),
        **roi_ranges(frame, ((uid, calls[uid]) for uid in range(start, present))),
        "teardown": _region(calls, present + 1, len(calls)),
        "roi_submit_uids": [i for i in range(start, present) if calls[i] in _SUBMITS],
    }


def _identity(path):
    with path.open("rb") as stream:
        return {"name": path.name, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def publish(output, dest, info):
    """Link the JSON before the capture. Roll back only our link on failure."""
    data = info["result"]
    if "regions" not in data:
        os.link(output, dest)
        return
    sidecar = dest.with_suffix(".json")
    meta = {
        "schema_version": 1,
        "api": "GLES" if data.get("profile") == "gles" else "Vulkan",
        "source": dict(_identity(Path(info["source"])), frames=data["source_frames"],
                       frame_index=info["frame_range"][0], draw_range=info["draw_range"]),
        "output": dict(_identity(output), name=dest.name, frame_index=0,
                       rgba8_sha256=data["frame_sha256"][0]),
        "indexing": "Zero-based frames and draws. Inclusive output Carbon UIDs, including internal packets.",
        "regions": data["regions"],
    }
    if "source_roi" in data["regions"]:
        meta["indexing"] += " Only source_roi uses original capture UIDs."
    if meta["api"] == "GLES":
        meta["regions"] = dict(data["regions"])
        for name, prefix in (("init", "prefix_"), ("roi", "")):
            region = meta["regions"].get(name)
            if region and prefix + "dispatches" in data:
                meta["regions"][name] = dict(region, recorded_draws=data[prefix + "draws"],
                                             recorded_dispatches=data[prefix + "dispatches"])
        meta["regions"]["frame_roi"] = meta["regions"]["roi"]
    temp = output.with_suffix(".json")
    temp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.link(temp, sidecar)
    try:
        os.link(output, dest)
    except OSError:
        if sidecar.is_file() and sidecar.samefile(temp):
            sidecar.unlink()
        raise
    info["sidecar"] = str(sidecar)
