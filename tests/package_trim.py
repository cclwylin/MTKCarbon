"""Package the six-frame fixture from verify_trim.py and rdc/verify.py."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

README = """# MTKCarbon 裁切範例

先用瀏覽器開啟 rdc.html 比較整幀和中間兩次 draw 的原生與回放畫面。六個單幀 .rdc、scene.gfxr、原廠 original.pvrcbn、MTK 的 scene.pvrcbn 均來自 tests/trim_scene.cpp。每幀 160 × 90、RGBA8。此資料包不含相依的工具，安裝及重跑步驟見主程式 docs/TRIM.md。

在此目錄中可使用以下指令。請將 MTK 設為已建置的 MTKCarbon 執行檔路徑。

```bash
sha256sum -c SHA256SUMS
"$MTK" convert all_frame2.rdc -o full.pvrcbn
"$MTK" trim all_frame2.rdc --frame 0 --draws 1-2 -o middle.pvrcbn
"$MTK" convert scene.gfxr -o whole.pvrcbn
"$MTK" trim original.pvrcbn --frames 1-3 -o range.pvrcbn
"$MTK" play middle.pvrcbn --profile full -o middle.rgba
"$MTK" play trim_2/output.pvrcbn --profile full -o reference.rgba
cmp middle.rgba reference.rgba
sha256sum middle.rgba
```

middle.rgba 的 SHA-256 為 6026d0cf10012693b1ffca8ad7db50d9ca393a3e19b08a4008372886bf2bb9fb。已生成的錄檔與比對結果請看 rdc.json 和 trim.json 中的 output 路徑。native.rgba 為完整原生六幀，control.rgba 為原生只畫第 1、2 號 draw 的六幀。新錄檔可能有不同的資源代號或壓縮內容，驗證以播放輸出為準。
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("scene_inputs", "rdc_inputs", "scene_results", "rdc_results", "gallery", "archive"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    files = {"README.md": README.encode(), "rdc.html": args.gallery.read_bytes()}

    def add(path, name, digest=None):
        data = path.read_bytes()
        if (digest and sha256(data).hexdigest() != digest) or name in files:
            raise ValueError(f"invalid or repeated file {path}")
        files[name] = data

    for test, source, results in [
        ("trim", args.scene_inputs, args.scene_results),
        ("rdc", args.rdc_inputs, args.rdc_results),
    ]:
        report = results / f"{test}.json"
        data = json.loads(report.read_text())
        if not data["passed"] or not all(row["passed"] for row in data["checks"]):
            raise ValueError(f"failed verification in {report}")
        add(report, report.name)
        for name, digest in data["inputs_sha256"].items():
            add(source / name, name, digest)
        for row in data["checks"]:
            name = row["output"]
            add(results / name, name, row["sha256"])
            if test == "rdc":
                for suffix in ("mtk.rgba", "pvr_0.png"):
                    output = Path(name).parent / suffix
                    add(results / output, output.as_posix())
    for file in ("native.rgba", "control.rgba"):
        add(args.rdc_results / file, file)
    files["SHA256SUMS"] = "".join(
        f"{sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())
    ).encode()
    with ZipFile(args.archive, "x", compression=ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr("Trim/" + name, data)


if __name__ == "__main__":
    main()
