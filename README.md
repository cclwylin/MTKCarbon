# MTKCarbon

在 Linux x86-64 錄製 Vulkan 與部分 EGL / OpenGL ES 呼叫，寫入 `.pvrcbn`，並重播支援的原廠錄檔。測試環境使用 Debian 13、Mesa lavapipe / llvmpipe 與 PVRCarbon 2026 R2（0.17，26.2@4801535a0756）。[格式筆記](docs/FORMAT.md) 只描述已驗證的資料結構。不同版本、Android、其他 ABI 和一般應用程式的相容性仍待驗證。

[建置與使用](#建置與使用) · [轉換與裁切](docs/TRIM.md) · [重現步驟](docs/TESTING.md) · [dEQP 交接與原始碼導覽](handoff.md) · [Sascha 90 測試結果](reports/sascha90-vulkan.csv)

此儲存庫包含錄製器、播放器、轉檔和裁切工具、測試程式與六份小型範例。原廠工具、完整場景素材和大型錄檔須另行準備。`reports/` 保留部分回歸測試的比對資料，完整 dEQP 驗證尚未結束，最新進度見[交接紀錄](handoff.md)。

## 建置與使用
需要 Python 3.11 以上、C11、C++17、GNU Make、Vulkan headers、loader、registry `vk.xml` 與 Mesa 軟體驅動。實測 Vulkan SDK 1.4.309。GLES 另需 EGL 和 GLES 開發函式庫，建置錄製器時使用 `GLES3/gl32.h`。可用 `VK_XML=/path/to/vk.xml` 指定和 headers 同一版本的 registry。請使用全新輸出路徑。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
make -j2 all gles
make test
./MTKCarbon record -o demo.pvrcbn -- ./examples/fill 0x11223344 64
./MTKCarbon inspect demo.pvrcbn --calls
./MTKCarbon play demo.pvrcbn -o demo.bin
./MTKCarbon play examples/triangle.pvrcbn -o triangle.rgba
./MTKCarbon play examples/renderheadless.pvrcbn --profile renderheadless -o render.rgba
```

`demo.bin` 應為 64 次重複的 `44 33 22 11`。`inspect --calls` 只提供部分指令的候選位置。`full` 使用自有 Vulkan layer 及由 registry 產生的編解碼器，可獨立重播支援的場景，無需原始應用程式或原廠工具。`offscreen` 需要與工作負載相符的讀回條件。`gles` 使用 EGL / GLES。舊版依賴原始程式的 `sascha` 和 `snl` 子命令及其測試詳見[早期紀錄](docs/HISTORY.md)，未計入上表。

```bash
./MTKCarbon record --profile full --rgba live.rgba -o bloom.pvrcbn -- \
  "$BIN/bloom" -b -bw 0 -bfs 1 -w 160 -h 90
./MTKCarbon play bloom.pvrcbn --profile full --frames 1 -o replay.rgba
cmp live.rgba replay.rgba
./MTKCarbon play pvrbatch.pvrcbn --profile offscreen --frames 1000 \
  --buffer-size 4096 -o blend.raw
sha256sum blend.raw
```

`full` 和 `renderheadless` 預設寫入可定位的 Zstandard（ZIP method 93）。若下游工具需要 Deflate，可在 `record` 的 `--` 前加入 `--compression deflate`。在 `full` 模式加上 `--align-buffers` 可將應用程式看到的 texel、uniform 和 storage buffer 偏移對齊下限提高到 256 bytes。此選項會影響應用程式的配置，預設關閉。詳見 [Sascha 90 錄檔大小比較](handoff.md#sascha-90-錄檔大小)。

只對可信來源的錄檔執行回放。播放器會提交包含 SPIR-V 的實際 GPU 工作，不能當作不受信任檔案的安全隔離環境。專案附 6 份小型錄檔，部分含 Sascha Willems 的編譯著色器，見 [MIT 授權](examples/SaschaWillems-LICENSE.md)。

## 統一輸出 .pvrcbn

可輸入 Vulkan 的 `.gfxr`、`.rdc`、`.pvrcbn` 或支援的 GLES `.pvrcbn`。轉換使用實際 GPU 重播，裁切可指定連續幀或單一幀內的連續 draw。索引從 0 開始，包含首尾。RenderDoc 目前支援只有一次最終呈現的 Vulkan 擷取，幀內索引固定為 0。原始 Aztec Normal 的 XCB 快照、Solar Bay Helios V4 RT 的離屏光追錄檔和 Manhattan 3.1 的多執行緒 GLES 錄檔可直接用 MTKCarbon 裁成單幀，無需 GFXReconstruct。其他格式的相依工具請見[裁切說明](docs/TRIM.md)。

```bash
./MTKCarbon trim Aztec-Normal-1920x1080-1fps-60frames.pvrcbn --frame 30 -o aztec30.pvrcbn
./MTKCarbon trim Solar-Bay-Helios-V4-RT-1920x1080-1fps-60frames.pvrcbn --frame 10 --timeout 5400 -o solar10.pvrcbn
./MTKCarbon trim Manhattan-3.1-1920x1080-1fps-60frames.pvrcbn --frame 10 -o manhattan10.pvrcbn
./MTKCarbon convert scene.gfxr -o full.pvrcbn
./MTKCarbon convert all_frame2.rdc -o frame.pvrcbn
./MTKCarbon trim all_frame2.rdc --frame 0 --draws 1-2 -o middle.pvrcbn
./MTKCarbon trim full.pvrcbn --frames 1-3 -o range.pvrcbn
```

多幀錄檔裁成單幀時會在輸出旁自動建立同名的 `.json`，標記 Init、Frame ROI、Shader ROI 和清理操作。`regions.frame_roi` 保留完整目標幀範圍，`regions.shader_roi` 從幀內第一筆 draw、dispatch 或 trace rays 到最後一筆，含首尾。詳見[區段定義](docs/TRIM.md#單幀裁切的-init-與-roi)。

## 目前覆蓋

[進度統計程式](tests/progress.py)分開列出原生 Pass、跳過、等待重播及雙向相同的數量。以下[首輪群組報告](reports/coverage.md)與單項回歸覆蓋部分相同測例，數量不可相加。

[Vulkan API 修復重測](reports/vk-repair.md)保留原始 101 例技術錯誤與 2,924 例讀回差異的逐例紀錄。修正後 3,021 例雙向相同，另 4 例為原廠無法正常錄製的驅動一致性測試，只有 MTK 錄製 → 原廠播放通過。原始批次與最新結果可以按測項名稱核對。

Vulkan 55 組、GLES 137 組均已跑過原生抽測。Vulkan 合併原版 dEQP 交叉驗證後有 **5,297 個不同名稱**，原廠錄 → MTK 播直接通過 5,297 例，反向直接通過 5,288 例。其餘 9 例需[位址轉換或空幾何改寫](reports/coverage.md)，只列入輔助結果。40 組至少一例雙向直接相符，另外 2 組有原生 Pass 但無可比對讀回，13 組的抽測只有 NotSupported。[GLES 首輪與交叉錄放](reports/gles-coverage.md)和[原生追加測試](reports/gles-screen.md)分別列出。以上均為已驗證範圍，未跑完全部 3,229,764 個 Vulkan 與 106,068 個 GLES 測例。

## 雙向錄放證據

每欄都是先寫出一份錄檔，再由另一套播放器執行。影像逐位元組比對，包含 alpha、浮點原始位元及不可見的顏色差異。任一位元不同、讀回數量不符或播放失敗都不計入通過。SHA-256 針對輸出資料。錄檔內的指標、壓縮方式和中繼資料可不同。

| 工作負載 | 原廠錄 → MTK 播 | MTK 錄 → 原廠播 | 比對內容 |
|---|---:|---:|---|
| [Aztec Ruins Normal](reports/aztec60.md) | 60/60 | 60/60 | Vulkan，0–59 秒，每秒一幀 |
| [Manhattan 3.0 與 3.1](reports/manhattan.md) | 120/120 | 120/120 | GLES，兩個場景各 60 秒 |
| Solar Bay V4、InVitro 2.0 | 120/120 | 120/120 | 0–59 秒，每秒一幀，InVitro 跨四段鏡頭 |
| [Sascha 90](reports/sascha90-vulkan.csv) | 90/90 | 90/90 | 89 份 160×90 首幀，另有 1024×1024 離屏圖 |
| [vkmark 預設 13 項](reports/vkmark60.json) | 780/780 | 780/780 | 每項連續 60 幀 RGBA8 |
| InVitro2、SNL | 120/120 | 120/120 | 各 60 幀 RGBA8 |
| Helios V4、V6 RT / CS / FS | 240/240 | 240/240 | 每模式 60 幀，每幀兩層 RGBA32F |
| [原版 dEQP-VK blend](reports/deqp-batch1000.csv) | 1,000/1,000 | 1,000/1,000 | 同一批次取得 1,000 份 32×32 離屏影像 |
| [改編 SimpleDraw](tests/deqp1000/README.md) | 1,000/1,000 | 1,000/1,000 | 原廠匯出幀號 0–999，1,000 個相異雜湊 |
| [dEQP-VK 緩衝區](reports/deqp.md) | 152/152 | 152/152 | 填入、更新與複製結果 |
| [dEQP-VK 計算著色器](reports/deqp-cs.md) | 3,962/3,962 | 3,962/3,962 | 5 個批次，4,311 次讀回 |
| [dEQP-GLES 影像](reports/gles-suite.md) | 562/562 | 562/562 | GLES2 / 3 / 3.1 共 41 案 |
| [GLES 3.1 compute.*](reports/gles-ssbo.md) | 202/202 | 202/202 | 195 案的 SSBO、原子計數器與 RGBA32UI |

以上列出已完成的特定測試集。另有 Vulkan 55 組與 GLES 137 組的分組抽測，與表內測項可能重疊。請查閱[群組報告](reports/coverage.md)中的失敗、跳過及未驗證項目。原生 dEQP 必須回報 Pass 才進入交叉比對。無法讀回輸出者單獨列出。尚未跑完清單中的每一個測例。

- **Sascha** 原始碼未調整時為 [179/180](reports/sascha90-original.csv)。`computecullandlod` 在 GPU 讀取期間更新 uniform buffer，重播結果會隨執行時序改變。[補丁](tests/sync_cull.sh) 僅重建該範例，等候相關 fence 並提前上傳資料，[重複驗證](reports/repeat-cull.json)兩方向均穩定。修正後比對 18,641,408 bytes，0 bit 差異。未把另外 10 個原廠或裝置受限的範例算入 90。
- **Benchmark** 使用 160×90 與固定時間或相機，驗證畫面正確性。vkmark 的兩個靜態特效有重複影像。SNL 固定 `LP_NUM_THREADS=1` 後，原生、錄製和播放六份資料一致。雙執行緒曾出現單像素差異。結果不代表原始解析度的速度。
- **原版 dEQP-VK** 每個錄製器各執行 1 次，產出 1 份檔案，每個播放器各播放 1 次。原生及四份資料的 4,096,000 bytes 雜湊均為 `8402bd319dac82caac61bce198f311ced5cb49f6f856fd57f68a5100b80c011b`。共有 689 種相異內容。這些離屏案例無 present，索引採 QPA 順序。[296 個 SNORM 能力跳過](reports/deqp-native-screen.csv)另外列出。
- **GLES** 以實際讀回時點為準，原廠端利用 EGL 選擇 RGBA8 並讀取結果。清屏回放只驗證顏色。另有分組繪圖，涵蓋頂點資料、VAO、間接繪製、深度與模板。尚未驗證任意圖形 shader、GL 擴充或多 context。
