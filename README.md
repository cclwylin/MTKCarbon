# MTKCarbon

在 Linux x86-64 錄製 Vulkan 與部分 EGL / OpenGL ES 呼叫，寫入 `.pvrcbn`，並重播支援的原廠錄檔。測試環境使用 Debian 13、Mesa lavapipe / llvmpipe 與 PVRCarbon 2026 R2（0.17，26.2@4801535a0756）。[格式筆記](docs/FORMAT.md) 只描述已驗證的資料結構。不同版本、Android、其他 ABI 和一般應用程式的相容性仍待驗證。

[建置與使用](#建置與使用) · [單幀匯出 C++](docs/CPP.md) · [轉換與裁切](docs/TRIM.md) · [重現步驟](docs/TESTING.md) · [dEQP 交接與原始碼導覽](handoff.md) · [Sascha 90 測試結果](reports/sascha90-vulkan.csv)

此儲存庫包含錄製器、播放器、轉檔和裁切工具、測試程式與六份小型範例。原廠工具、完整場景素材和大型錄檔須另行準備。`reports/` 保留部分回歸測試的比對資料，完整 dEQP 驗證尚未結束，最新進度見[交接紀錄](handoff.md)。

## 單幀匯出 C++17

建置後可將一幀錄檔匯出為獨立專案。`main.cpp` 呼叫一次 `init.cpp` 的 `init()`，再重複執行 `roi.cpp` 的 `roi()`。加上 `--verify --repeat 2` 會先編譯，逐次核對兩次完整讀回。

```bash
./MTKCarbon export-cpp examples/triangle.pvrcbn -o triangle-cpp --verify --repeat 2
make -C triangle-cpp run REPEAT=3
```

影像專案需 zlib 開發套件。上例直接產生 `frame_0000.png` 至 `frame_0002.png`，並將三份原始讀回依序寫入 `frame.rgba`。詳見[可編輯欄位與支援範圍](docs/CPP.md)及 [Sascha 90 逐例比對](reports/sascha90-cpp.csv)。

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

## 只讀回最後一幀

`play --last-only` 執行完整錄檔，只讓播放器讀回最後一幀。`--frames` 指定預期的總幀數。以下三個例子都跑完 60 幀，輸出第 59 幀（從 0 起算）。回報 JSON 會列出 `frames=60`、`readback_frame=59` 和 `readback_frames=1`。不會改寫原始錄檔、單幀裁切檔或 ROI 註記。不加此選項時維持原本的回放行為。

```bash
./MTKCarbon play Aztec-Normal-1920x1080-1fps-60frames.pvrcbn \
  --profile full --frames 60 --last-only -o aztec59.rgba
./MTKCarbon play Manhattan-3.1-1920x1080-1fps-60frames.pvrcbn \
  --profile gles --frames 60 --last-only -o manhattan59.rgba
./MTKCarbon play Solar-Bay-Helios-V4-RT-1920x1080-1fps-60frames.pvrcbn \
  --profile offscreen --buffer-size 66355200 --frames 60 --last-only -o solar59.raw
```

| 回放路徑 | 減少的工作 | 保留的同步與限制 |
| --- | --- | --- |
| Vulkan `full` | 省去中間呈現時由讀回層加入的複製、提交與 fence 等待 | 一般錄檔仍逐幀呈現，照原樣傳遞 semaphore。 |
| Aztec Normal 原廠 XCB 快照 | 把獨立的 Setup 移至第 0 幀前的 Init，符合條件的暫存上傳每批最多 64 筆、32 MiB。用 semaphore 提交銜接中間幀，最後呈現一次。 | 保留應用程式的 fence、逐幀記憶體寫入及描述集更新，補足深度附件同步。單幀檔在[裁切時](docs/TRIM.md#直接裁切-aztec-normal)完成重排，回放時直接使用輸出順序。 |
| Manhattan 3.1 `gles` | 只在最後一次 EGL swap 前額外執行 `glReadPixels`。 | 保留所有 swap、錄檔的讀取及間接繪製參數檢查。比對原廠 RGB565 時見[裁切說明](docs/TRIM.md)。 |
| Solar Bay Helios V4 RT `offscreen` | 合併為一個 command buffer 和一次提交。只在最後複製兩個 RGBA32F 平面並等一次 queue idle。 | 保留所有 AS build、update 和 trace rays。以 `vkCmdUpdateBuffer` 和 barrier 排序逐幀變更的 TLAS 資料。限已驗證的單佇列 HD 封包結構、ordinal 1，不能搭配等待取樣。 |

這是離線回放選項，會改變提交時機。已在 Mesa 26.2.2 軟體驅動驗證。長時間的單次提交可能觸發實體 GPU 的逾時機制。若要分析原始 CPU 等待和提交時序，請使用原始錄檔。分開回放六個單幀檔時，每個檔案仍各自讀回一次。

### Aztec 的 Init 與 Frame ROI

對原廠 XCB 快照使用 `--last-only` 時，會先檢查記憶體綁定與映射、描述集、暫存命令及交換鏈依賴。通過檢查後，依原順序集中執行 Setup。先取得回放用的交換鏈影像並等待 acquire semaphore，再進行影像上傳。回到原 acquire 位置時，重新送出 semaphore 訊號，保留應用程式原本等待的對象。如果無法確認移動條件，保留 Setup 原位置及既有的分批處理，JSON 會顯示 `snapshot_setup.hoisted=false` 與原因。

當 `snapshot_setup.hoisted=true`，可查看 `init`、`frame_roi`、`teardown` 的 `queue_wait_idle`、`device_wait_idle`、`wait_for_fences` 與 `queue_submits`。範圍使用 `MTK_VERBOSE=1` 的原生回放記錄編號，從 0 起算，和裁切 JSON 中的 Carbon UID 分開計算。`frame_roi` 涵蓋這次回放的全部幀。實測 Aztec Normal 60 幀的 Init 有 552 次 queue idle，Frame ROI 中 queue idle 和 device idle 均為 0，保留 240 次 fence 等待。最後一次 device idle 位於 teardown。這些數字統計播放器送出的指令，不包含讀回層或驅動內部工作。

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
