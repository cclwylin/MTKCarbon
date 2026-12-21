# 單幀 trace 匯出 C++17

`./MTKCarbon export-cpp`（簡寫 `cpp`）把一幀輸出成可獨立編譯的專案。在 Linux x86-64 使用可信任的錄檔。匯出完整 Vulkan 或 GLES 時會在本機執行圖形指令，請先按[建置說明](../README.md#建置與使用)安裝相依套件並執行 `make -j2 all gles`。完整 Vulkan 需要與 headers 相符的 `vk.xml`，可設定 `VK_XML`。

## 從範例開始

在 MTKCarbon 根目錄執行下列指令。請為每次匯出指定尚未存在的目錄。

```bash
./MTKCarbon export-cpp examples/triangle.pvrcbn -o triangle-cpp --verify
cd triangle-cpp
make run
make preview
```

- `--verify` 會編譯並執行產生的程式，核對 MTKCarbon 播放結果的完整長度與 SHA-256。通過後才建立輸出目錄，內含已編譯的程式與讀回。省略時只產生原始碼和資源。
- `make` 編譯，`make run` 編譯並執行，`make clean` 移除建置產物與輸出。需要 C++17、GNU Make、相應的 Vulkan 或 EGL/GLES 開發套件和相容驅動。整個目錄可移到其他位置，不需要原始 trace、Python、MTKCarbon 或原廠播放器。
- 圖形案例會寫入緊密排列的 RGBA8 `frame.rgba`。安裝 ImageMagick 後，`make preview` 會重跑並寫入 `frame.png`，GLES 預覽會上下翻轉。純緩衝區結果存為 `frame.bin`。也可以在專案目錄執行 `./replay > result.raw`。
- `frame.json` 記錄匯出當下的格式、長度、尺寸與驗證狀態。修改 C++ 後重建不會改寫原始驗證結果。匯出的資源可能包含應用程式資料，分享前請檢查。

打開 `main.cpp`，把範例中的 `f.counts = {3};` 改成 `f.counts = {0};`，再跑 `make preview`。三角形會消失，只剩背景色。也可修改 `f.vertices`、`f.clear` 或 `f.matrices`。

## 修改完整 Vulkan 錄檔

```bash
./MTKCarbon export-cpp my-frame.pvrcbn -o frame-cpp --verify
cd frame-cpp
grep -nE 'Draw |vkCmdDraw|vkCmdDispatch|vkCmdSetViewport' main.cpp
```

`main.cpp` 依執行順序列出呼叫。一般的 `vkCmdDrawIndexed` 可直接修改第二個參數 `indexCount`。其他可直接編輯的內容包括一般 draw、dispatch、viewport、scissor、部分清除值、頂點與索引緩衝區綁定和 push constants。可用介面相容的 SPIR-V 取代擷取出的 `shader_*.spv`。

複雜呼叫使用 `captured::vk…(parameters(s, offset))`。對應的 C++ 函式在 `commands.cpp`，參數從 `parameters.bin` 的指定位移讀取。錄檔中的 handle 僅作查找鍵。外部資料依序從 `uploads.bin` 讀取，請保留相關上傳順序。修改繪製時仍需遵守 Vulkan 的資源生命週期和同步規則。此工具保留 GPU 呼叫與資料，無法還原應用程式原有的 C++ 類別或 GLSL 原始碼。

已驗證的完整 Vulkan 環境為 Vulkan SDK 1.4.309 與 Mesa lavapipe，使用單一 instance、單一 GPU 和一次 headless present。新版 MTKCarbon 的 `renderheadless` 透過線性影像讀回 1024 × 1024 RGBA8。專案附有對應的 Vulkan 讀回 layer。任意離屏工作負載、額外 instance 或不同驅動的相容性仍有限制。

## 其他輸入

- 單幀直接匯出。多幀可加 `--frame 1` 取第二幀，選擇範圍和外部工具依[裁切說明](TRIM.md)而定。一般多幀 Vulkan 需要 GFXReconstruct。裁切為建立狀態而保留的前置繪製也會出現在 C++ 中。
- 可用 `--profile` 指定解碼器。支援 `full`、`gles` 及儲存庫範例使用的 `triangle`、`renderheadless`、`clear`、`transfer`、`compute`。部分精簡格式只接受特定著色器與管線。
- GLES 支援一個 EGL pbuffer context 和一次緊密的 RGBA8 讀回，使用 Mesa surfaceless EGL、`GLES3/gl32.h`。可編輯 GLSL 字串與 GL 呼叫。多 context、負向錯誤測試、計算派送及映射操作不在此匯出範圍。
- `transfer` 的多個緩衝區依建立順序串接，各段長度見 `buffer_sizes`。精簡 `compute` 的結果是小端序 uint32 陣列。

## 重現 Sascha 90

使用已有的 MTKCarbon 單幀錄檔與對應的原生 RGBA8。下列測試不會啟動原廠工具或 dEQP。

```bash
python3 tests/sascha_cpp.py --captures "$CAPTURES" --scratch "$RUN" \
  --jobs 3 --output "$RUN/sascha90-cpp.csv"
```

`$CAPTURES` 使用現有 Sascha 批次目錄結構。一般案例讀取 `exact/<sample>/record/mtk.pvrcbn` 和 `recordings/<sample>/native.rgba`，離屏案例讀取 `renderheadless/{mtk.pvrcbn,native.rgba}`。每例執行 `export-cpp --verify`，再將 C++ 讀回和原生畫面逐位元組比對。成功後刪除測試用專案並保留結果和日誌。重用相同的 `$RUN` 會略過輸入雜湊一致的成功案例，修改匯出器或環境後請換新目錄。

[逐例結果](../reports/sascha90-cpp.csv) 包含 89 個 160 × 90 呈現畫面和 1 個 1024 × 1024 線性影像。`computecullandlod` 沿用基準的 UBO 同步修正版。`draws` 和 `dispatches` 是對應指令數，光線追蹤命令另外執行，不列為一般 draw 或 dispatch。可用以下指令另測修改程式後重建，以及線性影像讀回。

```bash
MTK_CPP_TEST=1 \
MTK_CPP_FULL_TRACE="$CAPTURES/exact/triangle/record/mtk.pvrcbn" \
MTK_CPP_HEADLESS_TRACE="$CAPTURES/renderheadless/mtk.pvrcbn" make test
```
