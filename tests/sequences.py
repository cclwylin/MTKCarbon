#!/usr/bin/env python3
"""Create the portable frame inspector from the unmodified test outputs.

V6 previews need NumPy. Comparisons and SHA-256 always use the raw, full precision payload.
"""

import argparse
import base64
import io
import json
from pathlib import Path
from PIL import Image
from bitexact import digest, ROOT

KEYS = ["pvr_live", "mtk_play", "mtk_live", "pvr_play"]
W, H = 160, 90
SIZE = W * H * 4
assets = {}
runs = []


def splits(raw, length, n):
    if len(raw) != length * n:
        raise ValueError(f"expected {n} x {length}, received {len(raw)}")
    return [raw[p : p + length] for p in range(0, len(raw), length)]


def lighting_preview(data, width, height):
    """Visualize direct and indirect light. Fourth components are geometry guides."""
    import numpy as np

    a = np.frombuffer(data, dtype="<f4").reshape(2, height, width, 4)
    linear = np.maximum(0, a[0, :, :, :3] + a[1, :, :, :3])
    rgb = np.nan_to_num(linear / (1 + linear)) ** (1 / 2.2)
    return Image.fromarray((255 * rgb.clip(0, 1)).astype("uint8"))


def preview(data, fmt):
    if fmt == "RGBA8":
        return Image.frombytes("RGBA", (W, H), data)
    import numpy as np

    if fmt == "2 × RGBA32F":
        return lighting_preview(data, W, H)
    if fmt == "r16g16_sfloat":
        values = np.frombuffer(data, dtype="<f2").reshape(32, 32, 2).astype("float32")
        return Image.fromarray(
            np.pad((np.nan_to_num(values).clip(0, 1) * 255).astype("uint8"), ((0, 0), (0, 0), (0, 1)))
        )
    if fmt == "a2b10g10r10_unorm_pack32":
        u = np.frombuffer(data, dtype="<u4").reshape(32, 32)
        c = [((u >> (10 * i)) & 1023) * 255 // 1023 for i in range(3)] + [(u >> 30) * 85]
        return Image.fromarray(np.stack(c, axis=2).astype("uint8"))
    return Image.frombytes("RGBA", (32, 32), data)


def save_asset(raw, fmt, flip):
    key = digest(raw) + fmt + ("-flip" if flip else "")
    if key not in assets:
        picture = preview(raw, fmt)
        if flip:
            picture = picture.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        f = io.BytesIO()
        picture.save(f, format="PNG", compress_level=4)
        assets[key] = base64.b64encode(f.getvalue()).decode()
    return key


def add(
    name,
    streams,
    fmt="RGBA8",
    n=60,
    details="",
    start=0,
    labels=None,
    flip=False,
    display=None,
    reference=False,
    names=None,
):
    size = 4096 if labels else 460800 if fmt == "2 × RGBA32F" else SIZE
    if len(streams) != 4 or n < 1:
        raise ValueError("four nonempty streams required")
    if names and len(names) != n:
        raise ValueError("case name count mismatch")
    values = [splits(v, size, n) for v in streams]
    if display:
        display = [splits(v, SIZE, n) for v in display]
    rows = []
    for i, data in enumerate(zip(*values, strict=True)):
        ids = [digest(v) for v in data]
        actual = labels[i].split(".format.")[1].split(".")[0] if labels else fmt
        keys = [
            save_asset(display[j][i] if display else v, "RGBA8" if display else actual, flip)
            for j, v in enumerate(data)
        ]
        diff = [
            0 if a == b else sum((x ^ y).bit_count() for x, y in zip(a, b, strict=True))
            for a, b in [(data[0], data[1]), (data[2], data[3])]
        ]
        rows.append([keys, ids, diff, actual, labels[i] if labels else names[i] if names else ""])
    runs.append(
        dict(
            name=name,
            frames=rows,
            start=start,
            details=details,
            reference=reference,
            bytes=size,
            distinct=len(set(r[1][0] for r in rows)),
        )
    )
    print(name, len(rows), sum(sum(row[2]) for row in rows), flush=True)


def buffers(folder, suffix=".raw", dash=False):
    return [
        (folder / ((name.replace("_", "-") if dash else name) + suffix)).read_bytes() for name in KEYS
    ]


def load(a):
    if a.aztec:
        meta = json.loads((a.aztec / "aztec60.json").read_text())
        if meta["time_ms"] != list(range(0, 60000, 1000)):
            raise ValueError("expected the entire first minute of Aztec")
        offset = meta["warmup_excluded"] * SIZE
        frames = [b[offset:] for b in buffers(a.aztec, ".rgba")]
        for k, data in zip(KEYS, frames, strict=True):
            if digest(data) != meta["streams"][k]["sha256"]:
                raise ValueError(f"Aztec checksum mismatch in {k}")
        add(
            "Aztec Ruins · Normal · Vulkan",
            frames,
            details="160 × 90 · 場景時間每秒 1 幀，略過暖機。原始 RGBA8 含 Alpha。",
            names=[
                f"{ms // 1000} 秒 · present #{i + meta['warmup_excluded']}"
                for i, ms in enumerate(meta["time_ms"])
            ],
        )
    if a.manhattan:
        for v in ("30", "31"):
            add(
                f"Manhattan {v[0]}.{v[1]} · GLES",
                buffers(a.manhattan / ("correct" + v), ".rgba"),
                details="160 × 90 · 每秒 1 幀。預覽上下翻轉，RGBA8 含 Alpha，雜湊保留 glReadPixels 列順序。",
                names=[f"第 {i} 秒" for i in range(60)],
                flip=True,
            )
    if a.solar:
        add(
            "Solar Bay · 每秒一幀",
            buffers(a.solar),
            "2 × RGBA32F",
            display=buffers(a.solar, ".rgba"),
            details="160 × 90 · 兩層光照原始浮點資料，含第 4 分量。預覽採應用程式後製畫面。",
            names=[f"第 {i} 秒" for i in range(60)],
        )
    if a.vitro:
        add(
            "InVitro 2.0 · 每秒一幀",
            buffers(a.vitro),
            details="160 × 90 · 四段鏡頭，依原始場景設定更新幾何數量。RGBA8 含 Alpha。",
            names=[f"第 {i} 秒 · 原始幀 {30 * i}" for i in range(60)],
        )
    if a.iv:
        add("InVitro2 · Lab", buffers(a.iv), details="160 × 90 · 實驗室場景，原始 RGBA8", start=288)
    if a.snl:
        add(
            "SNL · Aster Basin",
            buffers(a.snl, dash=True),
            flip=True,
            details="160 × 90 · 29 秒起，每幀前進 1/60 秒。預覽上下翻轉，雜湊保留 GPU 列順序。",
        )
    if a.v4:
        add(
            "Solar Bay · Helios V4",
            buffers(a.v4),
            "2 × RGBA32F",
            display=buffers(a.v4, ".rgba"),
            details="160 × 90 · 預覽為應用程式後製結果。比對涵蓋兩層浮點資料。",
        )
    if a.v6:
        for mode in ("rt", "cs", "fs"):
            add(
                "Helios V6 · " + mode.upper(),
                buffers(a.v6 / mode),
                "2 × RGBA32F",
                details="160 × 90 · 預覽為兩層光照的色調映射。逐位元比對包含兩層的第 4 分量。",
            )
    if a.vkmark:
        cases = json.loads((a.vkmark / "vkmark60.json").read_text())["results"]
        folders = sorted(a.vkmark.glob("[0-9][0-9]-*"))
        for folder, name in zip(folders, cases, strict=True):

            def rgba(i):
                with Image.open(folder / "mtk" / f"pvr_{i}.png") as im:
                    if im.mode != "RGBA" or im.size != (160, 90):
                        raise ValueError("wrong vkmark format")
                    return im.tobytes()

            streams = [
                (folder / d / f).read_bytes()
                for d, f in [("pvr", "live.rgba"), ("pvr", "replay.rgba"), ("mtk", "live.rgba")]
            ] + [b"".join(rgba(i) for i in range(60))]
            add("vkmark · " + name, streams, details="160 × 90 · 60 Hz 測試時鐘，含原始 Alpha。")
    if a.batch:
        add(
            "dEQP-VK · blend",
            [
                (a.batch / (tag + ".raw")).read_bytes()
                for tag in ("pvrbatch", "mtkplay", "mtkbatch", "pvrplay")
            ],
            n=1000,
            labels=(a.batch / "batch1000").read_text().splitlines(),
            details="原版 CTS · 32 × 32 離屏讀回。預覽轉為 8 位元，原始資料依 Vulkan 格式比對。",
        )
    if a.simple:
        add(
            "SimpleDraw · 改編版",
            buffers(a.simple, ".rgba"),
            n=1000,
            details="160 × 90 · 固定幾何，每幀改變頂點顏色。此項獨立於原版 CTS。",
        )

    if a.gles:
        for k, n, tag in [
            ("gles2", 278, "GLES2 · color_clear"),
            ("gles3", 278, "GLES3 · color_clear"),
            ("gles31", 6, "GLES 3.1 · primitive_bounding_box.clear"),
        ]:
            base = a.gles / k
            streams = [
                (base / (name + ".rgba")).read_bytes()
                for name in ("native", "mtk_play", "mtk_live", "pvr_play")
            ]
            add(
                tag,
                streams,
                n=n,
                reference=True,
                flip=True,
                details="160 × 90 · RGBA8。第一組以原生 glReadPixels 為基準。上下翻轉僅用於顯示。",
            )

    if a.graphics:
        sets = {}
        for info in sorted(a.graphics.glob("*/result.json")):
            case = json.loads(info.read_text())
            if case.get("cross") != "Both":
                continue
            raw = [
                (info.parent / (tag + ".raw")).read_bytes()
                for tag in ("reference", "mtk_play", "mtk_live", "pvr_play")
            ]
            if {len(b) for b in raw} != {case["images"] * SIZE}:
                raise ValueError("incomplete image probe")
            if {digest(b) for b in raw} != {case["reference_sha256"]}:
                raise ValueError("case output hash mismatch")
            key = case["name"].split(".")[0]
            sets.setdefault(key, []).append((case, raw))
        for key, rows in sorted(sets.items()):
            names = [c["name"] for c, _ in rows for index in range(c["images"])]
            streams = [b"".join(raw[j] for _, raw in rows) for j in range(4)]
            add(
                key + " · 分組繪圖",
                streams,
                n=len(names),
                names=names,
                reference=True,
                flip=True,
                details="160 × 90 · RGBA8。第一組以原生 glReadPixels 為基準。上下翻轉僅用於顯示。",
            )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in (
        "manhattan",
        "solar",
        "vitro",
        "aztec",
        "iv",
        "snl",
        "v4",
        "v6",
        "vkmark",
        "batch",
        "simple",
        "gles",
        "graphics",
    ):
        p.add_argument("--" + flag, type=Path)
    p.add_argument("dest", type=Path)
    a = p.parse_args()
    load(a)
    if not runs:
        p.error("no inputs")
    template = (ROOT / "tests/sequences.html").read_text()
    encoded = json.dumps(dict(runs=runs, assets=assets), ensure_ascii=False, separators=(",", ":"))
    a.dest.write_text(template.replace("@@DATA@@", encoded.replace("<", r"\u003c")))
    return int(any(any(any(r[2]) for r in s["frames"]) for s in runs))


if __name__ == "__main__":
    raise SystemExit(main())
