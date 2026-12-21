"""Decide which regression can run from the four dEQP checkpoint summaries."""

import argparse
from pathlib import Path
import time

from progress import snapshot
from repair_status import MovingFamily, audit, current_api, current_family
from gles_all_cross import DRIVER_TIMING


def phase(report, repairs, binding=None, *, other_mtk_only=0):
    if not repairs["ready"] or (binding is not None and not binding["ready"]):
        return "repair"
    total = report["totals"]
    # A large pending queue must never conceal a fresh difference or error.
    vk = report["workers"]["vk_cross"]
    gl = report["workers"]["gles_cross"]
    vendor_errors = sum(
        c.get("driver_probe_vendor_record_error", 0) + c.get("vendor_fd_play_unimplemented", 0)
        for c in repairs["counts"].values()
    )
    if binding is not None:
        vendor_errors += binding["counts"].get("cross_error", {}).get("vendor_layout_play_unimplemented", 0)
    if vk["status"].get("cross_error", 0) != vendor_errors:
        return "repair"
    # Every self-play success must have passed the independent journal audit.
    verified = sum(a["counts"].get("mtk_only", {}).get("mtk_only", 0)
                   for a in (repairs, binding) if a is not None)
    if vk["status"].get("mtk_only", 0) != verified + other_mtk_only:
        return "repair"
    if any(n for s, n in vk["status"].items() if s not in {"pass", "no_readback", "cross_error", "mtk_only"}):
        return "repair"
    results = gl["results"]["total"]
    if any(n for s, n in results["cross"].items() if s not in {"Both", "NoReference", "DriverTiming"}):
        return "repair"
    excluded = gl.get("driver_timing", [])
    if (len(set(excluded)) != results["cross"].get("DriverTiming", 0)
            or len(excluded) != len(set(excluded)) or not DRIVER_TIMING.issuperset(excluded)):
        return "repair"
    if any(n for s, n in results.get("reference", {}).items()
           if s not in {"Comparable", "NoReadback", "ExcludedDriver"}):
        return "repair"
    for key, missing in (("pvr_to_mtk_result", "MissingReplayReadback"),
                         ("mtk_to_pvr_result", "MissingCaptureReadback")):
        directions = results.get(key, {})
        if (any(n for s, n in directions.items() if s not in {"Match", "Skipped", missing})
                or directions.get(missing, 0) > results["cross"].get("NoReference", 0)):
            return "repair"
    if total["native"]["other"]:
        return "repair"
    if total["native"]["pending"] or total["cross"]["pending_native_pass"]:
        return "deqp"
    if report["workers"]["gles"]["awaiting_retry"]:
        return "repair"
    if vk["current"] is not None or gl["state"] != "Complete":
        return "deqp"
    return "benchmark"


def current_phase(scratch):
    cross = scratch / "fullvk-cross"
    for attempt in range(5):
        report = snapshot(scratch)
        families = report["workers"]["vk_cross"]["families"]
        binding = families.get("binding_model")
        try:
            # Read the growing binding journal before the large, completed API
            # family. A worker can replace a batch between summary and audit.
            controls = (current_family(cross, binding, "binding_model")
                        if binding and any(binding["status"].get(k) for k in ("cross_error", "mtk_only")) else None)
            other_mtk_only = 0
            for group, expected in families.items():
                if group in ("api", "binding_model") or not expected["status"].get("mtk_only"):
                    continue
                checked = current_family(cross, expected, group)
                if not checked["ready"]:
                    return "repair"
                other_mtk_only += checked["counts"]["mtk_only"]["mtk_only"]
            return phase(report, current_api(cross, families["api"]), controls, other_mtk_only=other_mtk_only)
        except MovingFamily:
            if attempt == 4:
                raise
            time.sleep(0.15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    parser.add_argument(
        "--current-run", action="store_true",
        help="audit this run's published Vulkan API rows instead of the historical repair cohort",
    )
    args = parser.parse_args()
    if args.current_run:
        print(current_phase(args.scratch))
    else:
        print(phase(snapshot(args.scratch), audit(args.scratch / "fullvk-cross")))
