# 單幀 trace 匯出 C++17

`./MTKCarbon export-cpp`（簡寫 `cpp`）把一幀輸出成可獨立編譯的專案。在 Linux x86-64 使用可信任的錄檔。匯出完整 Vulkan 或 GLES 時會在本機執行圖形指令，請先按[建置說明](../README.md#建置與使用)安裝相依套件並執行 `make -j2 all gles`。完整 Vulkan 需要與 headers 相符的 `vk.xml`，可設定 `VK_XML`。

## 從範例開始

在 MTKCarbon 根目錄執行下列指令。請為每次匯出指定尚未存在的目錄。

```bash
./MTKCarbon export-cpp examples/triangle.pvrcbn -o triangle-cpp --verify --repeat 2
cd triangle-cpp
make run REPEAT=3
```

- `--verify` 會編譯並執行產生的程式，核對 MTKCarbon 播放結果的完整長度與 SHA-256。通過後才建立輸出目錄，內含已編譯的程式與讀回。省略時只產生原始碼和資源。
- `make` 編譯，`make run` 編譯並執行，`make clean` 移除建置產物與輸出。影像輸出需要 zlib 開發套件（Debian 的 `zlib1g-dev`）。編譯需要 C++17、GNU Make、相應的 Vulkan 或 EGL/GLES 開發套件和相容驅動。整個目錄可移到其他位置，不需要原始 trace、Python、MTKCarbon 或原廠播放器。
- 修改 `init.cpp` 的初始化和資源設定，或 `roi.cpp` 的單幀工作。已經錄好的 command buffer 可能在初始化時就包含繪圖，ROI 只需提交。修改任一檔後再跑 `make run` 即可重建。
- `main.cpp` 的主迴圈依序執行 `init()` 一次、`roi()` 一至一千次、`teardown()` 一次。每次執行同一幀，序號從 0 開始。可直接執行 `./replay --repeat 3 > result.raw`。執行時使用專案目錄，避免把二進位資料輸出到終端機。
- RGBA8 的 `make run REPEAT=3` 產生 `frame_0000.png` 至 `frame_0002.png`，並將三張未壓縮的影像串接到 `frame.rgba`。GLES 的原始資料由下往上，寫 PNG 時翻為由上往下。再次執行會覆寫相同序號。`make preview` 另將第一張複製到 `frame.png`。
- Helios 每次輸出 `frame_0000_layer0.png` 和 `frame_0000_layer1.png` 等兩張預覽。RGBA32F 的每個有限值限制在 0 到 1 後四捨五入到 8 位元，非有限值顯示為零。兩層的浮點原始值保留於 `frame.bin`，各層依序排列。非影像緩衝區只寫 `frame.bin`。
- `frame.json` 記錄匯出當下的格式、長度、尺寸與驗證狀態。修改 C++ 後重建不會改寫原始驗證結果。匯出的資源可能包含應用程式資料，分享前請檢查。

打開 `roi.cpp`，把範例中的 `f.counts = {3};` 改成 `f.counts = {0};`，再跑 `make preview`。三角形會消失，只剩背景色。也可修改 `roi.cpp` 的 `f.clear`、`init.cpp` 的 `f.vertices` 或 `f.matrices`。

## 修改完整 Vulkan 錄檔

```bash
./MTKCarbon export-cpp my-frame.pvrcbn -o frame-cpp --verify
cd frame-cpp
grep -nE 'Draw |vkCmdDraw|vkCmdDispatch|vkCmdSetViewport' init.cpp roi.cpp
```

`init.cpp` 和 `roi.cpp` 分別列出各階段的呼叫。一般的 `vkCmdDrawIndexed` 可直接修改第二個參數 `indexCount`。其他可直接編輯的內容包括一般 draw、dispatch、viewport、scissor、部分清除值、頂點與索引緩衝區綁定和 push constants。可用介面相容的 SPIR-V 取代擷取出的 `shader_*.spv`。

複雜呼叫使用 `captured::vk…(parameters(s, offset))`。對應的 C++ 函式在 `commands.cpp`，參數從 `parameters.bin` 的指定位移讀取。錄檔中的 handle 僅作查找鍵。外部資料依序從 `uploads.bin` 讀取，請保留相關上傳順序。修改繪製時仍需遵守 Vulkan 的資源生命週期和同步規則。此工具保留 GPU 呼叫與資料，無法還原應用程式原有的 C++ 類別或 GLSL 原始碼。

已驗證的完整 Vulkan 環境為 Vulkan SDK 1.4.309 與 Mesa lavapipe，使用單一 instance、單一 GPU 和一次 headless present。新版 MTKCarbon 的 `renderheadless` 透過線性影像讀回 1024 × 1024 RGBA8。專案附有對應的 Vulkan 讀回 layer。任意離屏工作負載、額外 instance 或不同驅動的相容性仍有限制。

## 其他輸入

- 單幀直接匯出。多幀可加 `--frame 1` 取第二幀，選擇範圍和外部工具依[裁切說明](TRIM.md)而定。一般多幀 Vulkan 需要 GFXReconstruct。裁切為建立狀態而保留的前置繪製也會出現在 C++ 中。
- 可用 `--profile` 指定解碼器。支援 `full`、`gles`、`helios`、`invitro`、`aster` 及儲存庫範例使用的 `triangle`、`renderheadless`、`clear`、`transfer`、`compute`。部分精簡格式只接受特定著色器與管線。
- GLES 支援一個 EGL pbuffer context 和一次緊密的 RGBA8 讀回，使用 Mesa surfaceless EGL、`GLES3/gl32.h`。可編輯 GLSL 字串與 GL 呼叫。支援 Manhattan 中使用的計算派送與唯讀映射，仍不適用於任意多 context 或負向錯誤測試。
- `transfer` 的多個緩衝區依建立順序串接，各段長度見 `buffer_sizes`。精簡 `compute` 的結果是小端序 uint32 陣列。

## 每十幀取樣

在 60 幀來源中選取第 0、10、20、30、40 幀。以下指令會為每幀保留裁切後的錄檔、JSON 和獨立 C++ 專案。將 `src` 換成相符的本機錄檔。

```bash
set -e
src=Aztec-Normal-1920x1080-1fps-60frames.pvrcbn
for n in 0 10 20 30 40
do
    name=Aztec-Normal-frame$n
    ./MTKCarbon trim "$src" --frame "$n" -o "$name.pvrcbn"
    ./MTKCarbon cpp "$name.pvrcbn" -o "$name" --verify --repeat 2
done
```

保留相鄰的裁切 JSON，匯出器以錄檔 SHA-256 核對後才使用其中的 ROI 邊界。單幀 Vulkan 的 headless 讀回層會保留已取得的交換鏈影像，使每輪都能使用錄製時指定的 framebuffer。每次繪圖後皆執行新的 GPU 讀回。需要前一幀同步狀態的單佇列工作會在裝置閒置後恢復 fence。外部狀態、跨幀累加、其他 GPU 和驅動可能改變結果，請逐次核對。

對特定版本的 In Vitro、SNL Aster 與 Solar Bay Helios，`trim --reference-raw FILE` 可重用同一幀的獨立來源讀回。前兩者需要 1920 × 1080 RGBA8，後者需要完整的兩層 RGBA32F。Helios 另可使用 `python3 tests/solar_cpp.py --source "$src" --scratch "$RUN" --repeat 2`，加上 `--dense` 會執行全部前置光追。

### 驗證紀錄

[Benchmark 逐幀結果](../reports/benchmark-cpp.csv) 記錄 Mesa 26.2.2 的取樣。每列的 `raw_sha256` 代表來源、裁切後的播放及兩次 C++ 輸出共同的單幀雜湊。每張 C++ PNG 均解碼為 RGBA 後與來源參照逐像素比對，欄位 `png_sha256` 與 `layer1_png_sha256` 記錄兩次輸出一致的 PNG 檔案雜湊。其他編碼器可以產生壓縮位元組不同但像素相同的 PNG。`archive_sha256` 對應合併所有分卷後的 ZIP。

## 重現 Sascha 90

使用 MTKCarbon 單幀錄檔與相同驅動下的原生 RGBA8。加上 `--check-png` 時需要 Python Pillow。下列測試不會啟動原廠工具或 dEQP。

```bash
python3 tests/sascha_cpp.py --captures "$CAPTURES" --scratch "$RUN" \
  --jobs 3 --repeat 2 --check-png --output "$RUN/sascha90-cpp.csv"
```

`$CAPTURES` 使用現有 Sascha 批次目錄結構。一般案例讀取 `exact/<sample>/record/mtk.pvrcbn` 和 `recordings/<sample>/native.rgba`，離屏案例讀取 `renderheadless/{mtk.pvrcbn,native.rgba}`。每例執行 `export-cpp --verify`，再將 C++ 讀回和原生畫面逐位元組比對。成功後刪除測試用專案並保留結果和日誌。重用相同的 `$RUN` 會略過輸入雜湊一致的成功案例，修改匯出器或環境後請換新目錄。

[逐例結果](../reports/sascha90-cpp.csv) 包含 89 個 160 × 90 呈現畫面和 1 個 1024 × 1024 線性影像。`computecullandlod` 沿用基準的 UBO 同步修正版。`draws` 和 `dispatches` 是對應指令數，光線追蹤命令另外執行，不列為一般 draw 或 dispatch。可用以下指令另測修改程式後重建，以及線性影像讀回。

```bash
MTK_CPP_TEST=1 \
MTK_CPP_TIMELINE_TRACE="$CAPTURES/exact/timelinesemaphore/record/mtk.pvrcbn" \
MTK_CPP_FULL_TRACE="$CAPTURES/exact/triangle/record/mtk.pvrcbn" \
MTK_CPP_HEADLESS_TRACE="$CAPTURES/renderheadless/mtk.pvrcbn" make test
```


[Mesa 26.2.2 雙次執行結果](../reports/sascha90-cpp-mesa262.csv) 另列 90 組輸入、原生畫面、MTK 播放、C++ 和 PNG 雜湊。用該驅動重建全部原生基準，沿用 78 份可播放的錄檔，另用 MTKCarbon 重錄兩個多重取樣、八個光追、`shaderobjects`、`textoverlay`。這些錄檔受裝置能力、驅動專用二進位資料和顯示文字影響。請保留原始基準與新錄檔的對應關係。對於 `timelinesemaphore` 的零起始時間軸與完整暫存上傳，重複 ROI 時會重建時間軸並還原粒子初始資料，避免模擬推進到下一幀。
