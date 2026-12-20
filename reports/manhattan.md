# GFXBench Manhattan 3.0 與 3.1 的 GLES 雙向錄放驗證

兩個場景各連續執行 60 幀。每幀擷取 160 × 90 RGBA8 原始像素，包含 alpha。所有錄製與跨工具播放的結果均與原生 Mesa 逐幀相同。每個場景的 60 張畫面互不相同，沒有單色幀。

| 場景 | PVR 錄製 → MTK 播放 | MTK 錄製 → PVR 播放 | 兩方向相異位元 | 每份錄檔的 draw / dispatch | 明細 |
|---|---:|---:|---:|---:|---|
| `gl_manhattan` 3.0 | 60/60 | 60/60 | 0 | 18,163 / 0 | [逐幀 SHA-256](manhattan30_60.csv) · [驗證結果](manhattan30_60.json) |
| `gl_manhattan31` 3.1 | 60/60 | 60/60 | 0 | 14,962 / 300 | [逐幀 SHA-256](manhattan31_60.csv) · [驗證結果](manhattan31_60.json) |

## 驗證方式

- 在 Debian 13 x86-64 使用 Mesa llvmpipe 25.0.7、EGL surfaceless pbuffer、RGBA8、24 位元深度、8 位元模板、無 MSAA。原廠工具為 PowerVR PVRCarbon 2026 R2，版本 0.17，組建 26.2@4801535a0756。
- 使用原始 Manhattan DXT1 場景。三次執行分別為原生、原廠錄製與 MTKCarbon 錄製。每次都從 0 毫秒開始，以固定 1,000 毫秒步進到 59,000 毫秒。載入畫面只執行 `glFlush`，場景幀才呼叫 `eglSwapBuffers`。[時序檢查](../tests/manhattan/config.py) 核對每幀動畫時間、呈現順序、兩筆測試結果的狀態及幀數。這組設定用於驗證畫面重現性，不提供效能分數。
- [EGL 測試程式](../tests/manhattan/platform.patch) 每次呈現前在預設 framebuffer 直接透過主機 GLES 程式庫讀取像素，繞過錄製代理，另存原始資料。兩份錄檔各交由另一套播放器執行。原廠播放時另以 EGL 觀測器擷取畫面，並用 `--preserve-alpha` 輸出 PNG。把 PNG 的列順序轉為 OpenGL 的由下而上後，逐位元組核對兩份讀回。
- 五組輸出每組均為 3,456,000 位元組。逐幀比較原生與其餘四組，並分別比較每次錄製時的即時畫面與其跨工具播放結果。CSV 每列包含動畫時間及五組像素各自的 SHA-256。
- [驗證程式](../tests/manhattan/run.py) 另外呼叫原廠 `PVRCarbonToTxt` 解析兩種錄檔，核對 60 次成功的 EGL 呈現，以及每幀繪圖、計算派送的呼叫名稱與順序。連第 0 幀的六次零頂點 `glDrawArrays` 和六次零實例 `glDrawArraysInstanced` 也列入。JSON 保留錄檔、呼叫順序和完整讀回的雜湊。呼叫順序的雜湊以每行「十進位幀號、空格、函式名稱、換行」計算，範圍限於 draw 和 dispatch。

## 重現

準備已解壓的 GFXBench-5-89aa956f 原始碼包，內含 `gfxbench/` 與 `extras/`。先驗證原始套件及安裝 [build.sh](../tests/manhattan/build.sh) 所列的 Debian 依賴，另需 Python 3.10 以上、Pillow、Mesa EGL/GLES 與原廠 Linux x86-64 工具。以下從 MTKCarbon 目錄執行，`GFX` 與 `PVR` 均設為絕對路徑。

```bash
export GFX=/path/to/GFXBench-5-89aa956f
export PVR=/path/to/PVRCarbon
work=$(mktemp -d)
(cd "$GFX" && python3 extras/fetch-data.py manhattan)
bash tests/manhattan/build.sh "$GFX" "$work/build"
source "$work/build/runtime"
make gles
for version in 30 31; do
    python3 tests/manhattan/run.py "$MANHATTAN_PACKAGE" "$work/run$version" \
        --version "$version" --frames 60
done
```

使用 [Kishonti GFXBench 版本 89aa956f](https://github.com/Kishonti-Opensource/gfxbench/tree/89aa956f43836798d1eaaab8ec32d3dc8b02eead)，Copyright © 2005–2025 Kishonti Ltd. 原始碼採 BSD 3-Clause，場景資產採 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，詳見 [GFXBench 授權條款](../tests/aztec/GFXBench-LICENSE.md)。本測試調整 Linux 編譯、[呈現與時間記錄](../tests/manhattan/time.patch)、EGL pbuffer 及像素觀測，原始場景資產未修改。
