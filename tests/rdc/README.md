# RenderDoc 的六幀 Vulkan 測試資料

此測試使用 `tests/trim_scene.cpp` 原本的六次呈現。每幀有四次繪製，RenderDoc 產生六個獨立的單幀 `.rdc`。測試會由 RenderDoc 本身讀回各次繪製和呈現後的畫面，再對照程式直接執行所得的資料。跨格式輸出可另用這些畫面作為基準。

## 建立錄檔與原生基準

在專案根目錄執行。測試環境是 Linux x86-64、Mesa lavapipe 25.0.7、RenderDoc 1.24。請先將 `VK_DRIVER_FILES` 指向支援 `VK_EXT_headless_surface` 的 lavapipe ICD。需有 C、C++17 編譯器、make、Vulkan 開發檔、glslangValidator、Python 3、curl、dpkg-deb、libX11、libX11-xcb、libxcb 和 libxcb-keysyms。無須開啟視窗。

```bash
work=$(mktemp -d)
bash tests/rdc/acquire.sh "$work/tools"
source "$work/tools/env.sh"
make -C tests/rgba
bash tests/trim_scene.cpp "$work/scene"
bash tests/rdc/capture.sh "$work/scene" "$work/run"
```

`acquire.sh` 從 Debian 12 的套件庫下載固定版本，逐一核對 SHA-256，將 RenderDoc、相容的 Python 3.11 和相關套件解壓到指定的新目錄。只調整該目錄內 Vulkan 圖層的函式庫路徑。重新開啟終端機後，讀回檔案前需再載入同一份 `env.sh`。

## 比對方式

- `control00.rgba` 至 `control03.rgba` 分別由原生程式直接執行前一、二、三、四次繪製取得，每個檔案各含六幀。讀回觀測層會保留 alpha。
- `trigger.c` 在程式建立 Vulkan instance 前呼叫 RenderDoc 的 `TriggerMultiFrameCapture(6)`。場景的 Vulkan 參數及指令不變。
- `all_frame0.rdc` 至 `all_frame5.rdc` 依時間排列。第三幀為 `all_frame2.rdc`。本次繪製事件編號為 8、10、12、14，呈現為 18。腳本實際依 RenderDoc 回傳的事件種類和輸出資源選擇目標。
- `reference.py` 用 `SetFrameEvent` 和 `GetTextureData` 讀取 160 × 90 貼圖。BGRA8 只交換紅藍通道，保留原始方向和 alpha。每份 `all_frameN_drawE.rgba` 或 `all_frameN.rgba` 均為 57,600 位元組，無標頭。
- `reference.json` 記錄錄檔與影像雜湊、事件編號和差異位元數。六次呈現和二十四次繪製分別比對。任何差異都會讓程序以非零狀態結束。

若只想重新讀取第三幀，可在同一環境中指定新的輸出目錄。省略 `--native-dir` 時只讀回影像，不會宣稱通過比對。

```bash
python3.11 tests/rdc/reference.py --output "$work/third" \
    --native-dir "$work/run" "$work/run/all_frame2.rdc"
```

## 驗證轉換與裁切

完成上述測試後，指定 `PVR` 為 PVRCarbon 2026 R2 的安裝目錄。在專案的 Python 環境中執行，並將 `GFXROOT` 指向含有 `bin/`、`lib/` 和 `share/vulkan/` 的 GFXReconstruct 安裝目錄。完整轉換透過 RenderDoc 的 Python 3.11 介面和 Vulkan 重播進行。裁切另使用 GFXReconstruct 依繪製指令實際提交的順序篩選。本次使用 GFXReconstruct 0.9.18。

```bash
make
python3 tests/rdc/verify.py "$work/run" "$work/verify" --rdc-python python3.11
```

測試逐一執行全幀轉換，再保留繪製編號 1、2 輸出另一份錄檔。每個 `.rdc` 只有一幀，因此 `--frame` 固定為 0。第三幀的兩種操作可分別執行下列指令。

```bash
./MTKCarbon convert "$work/run/all_frame2.rdc" -o "$work/full.pvrcbn" --rdc-python python3.11
./MTKCarbon trim "$work/run/all_frame2.rdc" --frame 0 --draws 1-2 -o "$work/middle.pvrcbn"
```

`verify.py` 會重新編譯並直接執行完整場景和只繪製中間兩個圖案的場景，取得各六幀原生基準。它也透過 `PVRCarbonToTxt` 追蹤真正提交的繪製指令和位置，再用 MTKCarbon 與 PVRCarbonPlayer 各播放兩組錄檔。結果存入 `$work/verify/rdc.json`，包含每個播放器的 RGBA8 差異位元、位元組、像素和 alpha 差異位元組。

## Sascha Vulkan 範例

`sascha.py` 另測試原版 `triangle` 和 `texture` 的單幀完整轉換。將 `SASCHA_BIN` 指向為無視窗環境編譯的執行檔目錄，保留原有的著色器和資產路徑。以 `-b -bw 0 -bfs 1 -w 160 -h 90` 取得原生基準，再用相同參數另錄一幀。每個錄檔都會轉成 `.pvrcbn`，並由兩個播放器實際執行。結果寫入 `$work/sascha/rdc-sascha.json`。

```bash
python3 tests/rdc/sascha.py "$SASCHA_BIN" "$work/sascha" --rdc-python python3.11
```
