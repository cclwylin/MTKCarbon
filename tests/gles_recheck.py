#!/usr/bin/env python3
"""Retry native dEQP performance and multisample failures from gles_coverage.

No capture/replay is performed here. Pass a directory produced by
get_gles_suite.py and provide Mesa libraries and a Vulkan ICD for Zink.
"""

import argparse
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import gles_coverage as coverage


def msaa(suite, name, timeout):
    """Change only the driver for the prior 256x256, 4x MSAA retry."""
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        coverage.setup_job(suite, work)
        cmd = [
            str(x).replace("width=160", "width=256").replace("height=90", "height=256")
            for x in coverage.command(suite, name)
        ]
        cmd[-1] += "ms4"
        env = coverage.environment()
        env.update(GALLIUM_DRIVER="zink", MESA_LOADER_DRIVER_OVERRIDE="zink")
        rc = coverage.invoke(work, cmd, env, timeout, "native.log")
        result, reason = coverage.result(work, name, rc)
        qpa = work / "result.qpa"
        text = qpa.read_text(errors="replace") if qpa.is_file() else ""
        renderer = re.search(r'^#sessionInfo renderer "(.*)"', text, re.MULTILINE)
        if result == "Pass" and (not renderer or "zink" not in renderer[1].lower()):
            raise ValueError("Zink renderer not present in QPA")
        return {
            "name": name,
            "native256_zink": result,
            "reason": reason,
            "renderer": renderer[1] if renderer else "",
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=lambda p: Path(p).resolve())
    parser.add_argument("--timeout", type=float, default=45)
    parser.add_argument("--only", choices=("msaa", "timing"))
    parser.add_argument(
        "--case", action="append", help="restrict retries to an exact case (repeatable)"
    )
    args = parser.parse_args()
    args.work = None
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    pending = set(args.case or [])
    source = coverage.ROOT / "reports/gles-coverage.json"
    for case in json.loads(source.read_text())["cases"]:
        name = case["name"]
        if args.case and name not in args.case:
            continue
        if args.only != "msaa" and case["native"] in ("Timeout", "InternalError"):
            row = coverage.native(args, name)
        elif args.only != "timing" and ".multisample." in name and case.get("native256") == "Fail":
            row = msaa(args.suite, name, args.timeout)
        else:
            continue
        pending.discard(name)
        print(json.dumps(row), flush=True)
    if pending:
        parser.error("cases outside the selected retry set: " + ", ".join(sorted(pending)))


if __name__ == "__main__":
    main()
