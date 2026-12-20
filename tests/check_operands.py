#!/usr/bin/env python3
"""Cross-check the supported operands against PVRCarbonToTxt, before and after rewriting."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sascha_data

COMMAND = re.compile(
    r"vkCmd(Draw(?:Indexed)?(?:Indirect)?|Dispatch(?:Indirect)?|DrawMeshTasksEXT|TraceRaysKHR)"
    r"\(commandBuffer = (0x[0-9a-fA-F]+), (.+)\)"
)


def exported(tool, work, path):
    output = work / (path.stem + ".txt")
    run = subprocess.run(
        [tool, "--single-line", f"-o={output}", path],
        timeout=90,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=True,
    )
    if b"File loading has finished (0 errors" not in run.stdout:
        raise ValueError("incomplete export")
    rows, ids = [], {}
    with output.open(errors="replace") as stream:
        for line in stream:
            match = COMMAND.search(line)
            if not match:
                continue
            op, cb, fields = match.groups()
            # Compare dimensions, excluding SBT and buffer handles owned by the app.
            if op == "TraceRaysKHR":
                fields = "width = " + fields.rsplit(", width = ", 1)[-1]
            values = [
                int(f.split(" = ")[1], 0) for f in fields.split(", ") if not f.startswith("buffer = ")
            ]
            rows.append((op, ids.setdefault(cb, len(ids)), *values))
    return rows


def check(tool, src):
    row = {"case": src.parent.name}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            expected = exported(tool, work, src)
            if not expected:
                return dict(row, status="no_commands")
            actual = sascha_data.extract(src)
            if expected != actual:
                raise ValueError("original operands differ")
            target = work / "rewritten.pvrcbn"
            sascha_data.replace(src, target, actual)
            if sascha_data.extract(target) != expected or exported(tool, work, target) != expected:
                raise ValueError("rewritten operands differ")
            return dict(row, status="match", commands=len(actual))
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        return dict(row, status="failed", error=str(e))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("suite", type=Path)
    p.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    args = p.parse_args()
    tool = args.pvr / "CLI/Linux_x86_64/PVRCarbonToTxt"
    paths = sorted(args.suite.resolve().glob("*/reference.pvrcbn"))
    if not paths:
        p.error("no reference archives")
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda path: check(tool, path), paths))
    result = dict(
        total=len(rows),
        matches=sum(r["status"] == "match" for r in rows),
        commands=sum(r.get("commands", 0) for r in rows),
        cases=rows,
    )
    (args.suite / "operands.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["matches"], "archives matched,", result["commands"], "commands")
    return int(any(r["status"] == "failed" for r in rows))


if __name__ == "__main__":
    sys.exit(main())
