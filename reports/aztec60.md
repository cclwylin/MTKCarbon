# GFXBench Aztec Ruins Normal · Vulkan

動畫時間 0–59 秒，每隔一秒取一幀。原生程式、兩次錄製和兩次交叉播放的 60 幀均與原生結果逐位元相同，包含 alpha。原生畫面有 60 個不同的 SHA-256。取樣率是動畫時間的步進，無法由此推算效能。

| 錄製 → 播放 | 場景幀 | 差異位元 | 每份錄檔的 present / draw indexed / dispatch / submit |
|---|---:|---:|---|
| PVRCarbon → MTKCarbon | 60/60 | 0 | 61 / 47,658 / 272 / 3,095 |
| MTKCarbon → PVRCarbon | 60/60 | 0 | 61 / 47,658 / 272 / 3,095 |

[逐幀 SHA-256](aztec60.csv) · [錄檔及比對明細](aztec60.json)

- 每次執行使用 Vulkan `vulkan_5_normal`、160 × 90 RGBA8 及 Mesa lavapipe。先呈現一幀暖機畫面，之後以連續 60 次呈現取得 3,456,000 bytes。排除暖機後五份資料的 SHA-256 均為 `a7ffbb6df1e1d811c4bd5ac2a9d185bd01dd3da4044ef8f1b3c559f2a88f703d`。
- 原始碼來自 `GFXBench-5-Source-89aa956f.zip`，檔案 SHA-256 為 `600e0f6ce973e8c85f427f562543810a8e6a781b920f062f7a78ac835ee80d68`。[時序補丁](../tests/aztec/time.patch)控制場景時間及記錄呈現順序。[顯示補丁](../tests/aztec/headless.patch)以 XCB 處理事件，Vulkan 使用 headless surface。為避免即時自動調校改變 shader，三項工作群組大小固定為 8、16、128，詳見[設定](../tests/aztec/config.py)。
- 另以 `trim --frame 30` 裁切原廠錄檔。第 30 號 present 對應動畫第 29 秒。原生、裁切前後 MTK 重播及原廠重播均得到 `55b19f815810fa92bcdf32f3a256b56bf3ffa93d49d2fe78071ac672d32a9924`，見[裁切明細](trim-benchmarks.json)。

## 重現

需設定 `PVR` 和 `VK_DRIVER_FILES`，完成 MTKCarbon 建置，並安裝 Xvfb、xauth 與[建置腳本](../tests/aztec/build.sh)列出的依賴。`SRC` 指向解壓後含有 `extras` 的目錄。若使用已提供的兩份錄檔，只需執行最末一行的重播程式。

```bash
export LP_NUM_THREADS=1 OMP_NUM_THREADS=1
WORK=$(mktemp -d)
(cd "$SRC" && sha256sum -c SHA256SUMS.txt && python3 extras/fetch-data.py aztec)
bash tests/aztec/build.sh "$SRC" "$WORK/build"
tests/aztec/display.sh python3 tests/aztec/run.py "$WORK/build/tfw-pkg" "$WORK/aztec"
unzip /path/to/MTKCarbon-Aztec60.zip -d "$WORK"
python3 tests/aztec/replay.py "$WORK/Aztec60"
```
