"""Replay either dEQP image pair and compare every frame with the published native hash."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "tests/aster_readback"
REPORT = ROOT / "reports"


def check(raw, size, hashes):
    if len(hashes) != 1000 or raw.stat().st_size != size * 1000:
        raise ValueError("frame count or stream length mismatch")
    stream = hashlib.sha256()
    with raw.open("rb") as f:
        for index, expected in enumerate(hashes):
            image = f.read(size)
            if hashlib.sha256(image).hexdigest() != expected:
                raise ValueError(f"{raw}: SHA-256 mismatch at frame {index}")
            stream.update(image)
    print(f"{raw.name} 1000/1000 {stream.hexdigest()}", flush=True)


def verify(folder, pvr):
    with (REPORT / "deqp-batch1000.csv").open() as f:
        blend = [row["nativebatch_sha256"] for row in csv.DictReader(f)]
    draw = json.loads((REPORT / "deqp1000-adapted.json").read_text())
    cases = [
        ("blend", "batch", 4096, blend),
        ("simpledraw", "", 57600, [row["native"] for row in draw["frame_sha256"]]),
    ]
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("VK_LAYER_", "VK_ADD_LAYER_", "VK_INSTANCE_LAYERS", "MTK_", "PVRCARBON_"))
    }
    env.update(LP_NUM_THREADS="1", OMP_NUM_THREADS="1")
    with tempfile.TemporaryDirectory() as tmp:
        for group, suffix, size, hashes in cases:
            base = folder.resolve() / group
            dest = Path(tmp) / (group + "-pvr-to-mtk.raw")
            subprocess.run(
                [
                    ROOT / "MTKCarbon",
                    "play",
                    base / f"pvr{suffix}.pvrcbn",
                    "--profile",
                    "offscreen",
                    "--frames",
                    "1000",
                    "--buffer-size",
                    str(size),
                    "-o",
                    dest,
                ],
                env=env,
                cwd=tmp,
                check=True,
                timeout=900,
            )
            check(dest, size, hashes)
            if pvr:
                dest = Path(tmp) / (group + "-mtk-to-pvr.raw")
                player = pvr.resolve() / "Player/Linux_x86_64/PVRCarbonPlayer"
                log = subprocess.run(
                    [player, "--offscreen", base / f"mtk{suffix}.pvrcbn"],
                    env={
                        **env,
                        "VK_LAYER_PATH": str(CHECK),
                        "VK_INSTANCE_LAYERS": "VK_LAYER_MTKCarbon_check",
                        "MTK_CHECK_SIZE": str(size),
                        "MTK_CHECK_FRAMES": "1000",
                        "MTK_CHECK_RAW": str(dest),
                    },
                    cwd=tmp,
                    check=True,
                    timeout=900,
                    capture_output=True,
                )
                text = log.stdout + log.stderr
                if (
                    b"PVRCarbon|ERROR:" in text
                    or b"PVRCarbon|Finished" not in text
                    or b"File loading has finished (0 errors" not in text
                ):
                    raise ValueError(f"{group}: vendor playback failed")
                check(dest, size, hashes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path)
    parser.add_argument("--pvr", type=Path, help="also run MTK → PVR with this installation")
    args = parser.parse_args()
    verify(args.traces, args.pvr)
