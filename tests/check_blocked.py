#!/usr/bin/env python3
"""Re-run blocked one-frame Sascha controls in a new directory (Linux, Python 3.10+)."""

import argparse
import json
import os
from pathlib import Path
import re
import resource
import subprocess

EXAMPLES = (
    "conservativeraster",
    "descriptorbuffer",
    "descriptorheap",
    "descriptorheapuntyped",
    "deviceaddresscommands",
    "fragmentshaderbarycentrics",
    "hostimagecopy",
    "raytracinggltf",
    "raytracingtextures",
    "variablerateshading",
)
FLAGS = "-b -bw 0 -bfs 1 -w 160 -h 90".split()


def check(work, stage, cmd, **overrides):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            (
                "PVRCARBON_",
                "SASCHA_",
                "VK_SCREENSHOT_",
                "VK_INSTANCE_LAYERS",
                "VK_LAYER_",
                "VK_ADD_LAYER_",
                "VK_IMPLICIT_LAYER_PATH",
                "LD_PRELOAD",
            )
        )
    }
    env.update(LP_NUM_THREADS="2", OMP_NUM_THREADS="2")
    env.update({k: str(v) for k, v in overrides.items()})
    with (work / f"{stage}.log").open("wb") as f:
        try:
            result = subprocess.run(
                cmd,
                env=env,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            return {"timeout": True}
    text = (work / f"{stage}.log").read_text(errors="replace")
    answer = {"returncode": result.returncode}
    if stage == "player":
        answer["saved_frame"] = (work / "repeat_0.png").exists()
    else:
        answer["one_frame"] = bool(re.search(r"frames\s*:\s*1\b", text))
    missing = re.findall(r'Enabled device extension "(VK_\w+)" is not present', text)
    if missing:
        answer["missing_extensions"] = missing
    errors = [line for line in text.splitlines() if "PVRCarbon|ERROR:" in line]
    if errors:
        answer["first_error"] = errors[0][:250]
    return answer


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bin", type=Path, help="Sascha executable directory")
    p.add_argument("reference", type=Path, help="Sascha suite reference run directory")
    p.add_argument("output", type=Path, help="Directory for new logs and blocked.json")
    p.add_argument("--pvr", type=Path, default=os.getenv("PVR"), required="PVR" not in os.environ)
    args = p.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    args.output.mkdir(parents=True, exist_ok=True)
    pvr = args.pvr.resolve()
    rows = {}
    for name in EXAMPLES:
        work = args.output.resolve() / name
        work.mkdir()
        cmd = [args.bin.resolve() / name, *FLAGS]
        row = {"native": check(work, "native", cmd)}
        if name == "hostimagecopy":
            row["recorder"] = check(
                work,
                "recorder",
                cmd,
                VK_INSTANCE_LAYERS="VK_LAYER_POWERVR_carbon",
                VK_LAYER_PATH=pvr / "Recorder/Vk/Linux_x86_64",
                PVRCARBON_filename=work / "repeat.pvrcbn",
                PVRCARBON_frame_grab_enable="false",
                PVRCARBON_memory_tracking_mode="compare",
            )
        elif name in ("raytracinggltf", "raytracingtextures", "descriptorbuffer"):
            trace = args.reference.resolve() / name / "reference.pvrcbn"
            row["player"] = check(
                work,
                "player",
                [
                    pvr / "Player/Linux_x86_64/PVRCarbonPlayer",
                    "--offscreen",
                    "--capture-frames=0",
                    f"--capture-frames-path={work}",
                    "--capture-frames-filename-template=repeat_%frame",
                    trace,
                ],
            )
        rows[name] = row
        print(name, row, flush=True)
    (args.output / "blocked.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
