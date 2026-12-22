# 如何重跑

在專案根目錄完成 [建置](../README.md) 後使用 Bash。原廠錄製與回放對照需要自備 PVRCarbon Linux x86-64 安裝目錄，內有 `Recorder/Vk/Linux_x86_64`、`Player/Linux_x86_64`、`CLI/Linux_x86_64`。本次使用 PVRCarbon 2026 R2 公開安裝包，SHA-256 為 `ef3aebebc43353f081a8c5f68ecd706e7f84a0cd8cf5e8ab5a152b517b414a22`。工具不會自動載入原廠程式碼。

先依實際位置設定下列路徑。工作目錄應有足夠空間，可用全新目錄保留不同版本的實驗。Sascha 的基準和回放檔合計數 GiB。

```bash
export PVR=/opt/PVRCarbon
export VK_DRIVER_FILES=/usr/share/vulkan/icd.d/lvp_icd.x86_64.json
export MTK="$PWD/MTKCarbon"
export WORK="$(mktemp -d)"
unset VK_INSTANCE_LAYERS VK_LAYER_PATH
make -C tests/observe
```

若只想確認原廠能讀取自製錄檔，直接執行以下命令。檔案大小、指標及裝置資訊不需要跟原廠錄檔相同。

```bash
"$PVR/CLI/Linux_x86_64/PVRCarbonToTxt" --single-line -o="$WORK/triangle.txt" examples/triangle.pvrcbn
"$PVR/Player/Linux_x86_64/PVRCarbonPlayer" --offscreen \
  --capture-frames=0 --capture-frames-path="$WORK" examples/triangle.pvrcbn
```

## 現行雙向測試

`make -j2 all gles` 需要同版的 Vulkan SDK headers 與 `vk.xml`。建議先在無繪圖桌面的 Linux x86-64 使用單一 Mesa 軟體 ICD。避免混用外部 Vulkan layer。若另備以下外部測試封存檔，可以直接檢查兩組各 1,000 幀的 SHA-256。

```bash
export LP_NUM_THREADS=1 OMP_NUM_THREADS=1
unzip /path/to/MTKCarbon-dEQP1000.zip -d "$WORK/traces"
(cd "$WORK/traces" && sha256sum -c SHA256SUMS)
python3 tests/verify1000.py "$WORK/traces" --pvr "$PVR"
unzip /path/to/MTKCarbon-GLES.zip -d "$WORK/gles-traces"
(cd "$WORK/gles-traces" && sha256sum -c SHA256SUMS)
python3 tests/verify_gles.py "$WORK/gles-traces" --pvr "$PVR"
```

### 跨格式錄檔

[轉換和裁切說明](TRIM.md)包含 GFXReconstruct 工具設定和範圍定義。可直接使用[六份 RenderDoc 擷取](../tests/rdc/README.md)的建立與驗證腳本，或使用 `tests/verify_trim.py` 對照相同動畫的三種 Vulkan 錄檔。

### Sascha

原版和修正同步時序的版本使用不同目錄，保留差異供稽核。`sascha90.sh` 執行原生、原廠錄製與自播、兩個方向的獨立錄放，並輸出可直接開啟的圖庫。請使用可容納多 GiB 的磁碟。

```bash
bash tests/build_sascha.sh "$WORK/suite"
bash tests/sascha90.sh "$WORK/suite/build/bin" "$WORK/stock"
bash tests/sync_cull.sh "$WORK/suite" "$WORK/sync"
bash tests/sascha90.sh "$WORK/sync/bin" "$WORK/synchronized"
```

原版結果若有差異，第一個 `sascha90.sh` 會回傳非零。`sync_cull.sh` 只在新目錄修正一個範例，其餘繼續使用原始執行檔。

#### Sascha 90 錄檔大小

使用相同的 `sync/bin`，兩個錄製器各自執行一次。原廠使用 `memory_tracking_mode=compare`、關閉額外截圖並使用預設壓縮。89 例各取一張 160×90 的首幀，`renderheadless` 取 1024×1024 的離屏輸出。核對包含 alpha 的 RGBA8。裁切檔、負向對照和 PNG 都不列入大小統計。

```bash
python3 tests/summary90.py "$WORK/synchronized"
python3 tests/sascha_sizes.py "$WORK/synchronized" | tee "$WORK/synchronized/sascha90-sizes.json"
```

`summary90.py` 重新開啟六份讀回，核對原生、兩側錄製時的畫面及各次播放。大小報告要求 90 個不同案例、180 個通過的方向和相同的錄製畫面，逐檔核對 SHA-256 與長度。遇到重測時只讀取報告選定的那次錄檔。結果寫入 `sascha90-sizes.csv`。

- `pvr_bytes`、`mtk_bytes` 是完整的 `.pvrcbn` 檔案大小。`delta_bytes` 是 MTK 減原廠，`delta_pct` 的分母是原廠大小。整體百分比用兩側總量計算。
- `uncompressed_bytes` 與 `compressed_bytes` 分別加總 ZIP 目錄內所有成員的解壓長度和壓縮長度，兩者都不含 ZIP 檔頭及目錄。
- `sum_absolute_delta_bytes` 逐對取絕對差再相加，可避免不同案例的正負差異相抵。`within_one_percent` 是相對差距不超過 1% 的案例數。這兩項只描述檔案大小，畫面仍需逐位元一致。

原始基準使用 `5a70fcc` 的錄製器。新版也調整了實體裝置描述和外部記憶體更新，單獨切換 `--compression deflate` 只改壓縮格式。參考[交接與逐案報告](../handoff.md#sascha-90-錄檔大小)。

#### 重測原先超過 1% 的案例

本次以 `e0daf1c` 產生的完整 90 例結果為舊版。保留兩次錄檔與 `sascha90.json`，將 `OLD` 設為舊版輸出目錄。上面的 `synchronized` 使用當前預設設定。比較工具會核對兩次錄製的來源畫面和錄檔雜湊，依舊版的原始 byte 數挑出超過 1% 的案例。它呼叫 PVRCarbonToTxt 匯出公開呼叫名稱，並依照已驗證的單執行緒錄檔格式拆分各段。兩個輸出目錄都需要完整的測試檔。

```bash
python3 tests/sascha_outliers.py "$OLD" "$WORK/synchronized"
bash tests/sascha90.sh "$WORK/sync/bin" "$WORK/aligned" --align-buffers
python3 tests/sascha_outliers.py "$OLD" "$WORK/aligned"
```

若需固定原廠錄檔和原生畫面，可另建對照目錄，只重跑 89 例的 MTK 錄製與原廠播放。下方做法與本次對齊組相同，和上方全套重跑擇一使用。請保留來源目錄，因為對照組以連結讀取共同基準。

```bash
base=$(realpath "$WORK/synchronized")
out="$WORK/aligned"
mkdir "$out"
mkdir "$out/exact"
ln -s "$base/recordings" "$base/renderheadless" "$base/computecullandlod.patch" "$out/"
for d in "$base"/exact/*/; do
    sample=$(basename "$d")
    mkdir "$out/exact/$sample"
    ln -s "$d"reference "$d"reference.json "$d"play "$d"play.json "$out/exact/$sample/"
done
python3 tests/bitexact.py record "$WORK/sync/bin" "$out/recordings" "$out/exact" --align-buffers --jobs 4
python3 tests/summary90.py "$out"
python3 tests/sascha_sizes.py "$out"
python3 tests/sascha_outliers.py "$OLD" "$out"
```

結果為 `sascha90-outliers.csv`。各 `raw_*` 欄加總等於全部 ZIP 成員解壓後的長度差。`zstd_*` 欄只用於診斷，不替換實際檔案大小。MTK 自播另以 `MTKCarbon play` 讀取每個錄檔，按照各案的 `full` 或 `renderheadless` 模式，把原始 RGBA8 和原生及 MTK 錄製時的讀回逐 byte 核對。參見[30 例分析](../reports/sascha90-outliers.md)。

### dEQP-VK

版本 `c9056165c920332b4a208142a567b50b7fe3ed51`。`VK_DATA` 指向同版本 `external/vulkancts/data/vulkan`。完整資源包含 Amber 測例，須與可執行檔匹配。以下命令重建 1,000 張 blend 影像、全部群組清單、各組前八案與追加抽測。

```bash
export DEQP=/absolute/path/to/deqp-vk
export VK_DATA=/absolute/path/to/external/vulkancts/data/vulkan
python3 tests/deqp_batch.py "$DEQP" "$PVR" "$WORK/blend"
mkdir "$WORK/list"
ln -s "$VK_DATA" "$WORK/list/vulkan"
(cd "$WORK/list" && "$DEQP" --deqp-runmode=stdout-caselist | gzip -1 > "$WORK/listing.gz")
python3 tests/vk_groups.py index "$WORK/catalog" --listing "$WORK/listing.gz"
python3 tests/vk_groups.py run "$WORK/catalog" --data "$VK_DATA" --deqp "$DEQP" \
  --out "$WORK/groups" --limit 8 --batch 8 --jobs 2 --isolate ray_query
python3 tests/vk_groups.py run "$WORK/catalog" --data "$VK_DATA" --deqp "$DEQP" \
  --out "$WORK/additional" --cases tests/vk-additional.txt --batch 1 --jobs 2
```

分組腳本對任何未取得讀回或交叉比對不通過的項目回傳非零。`--keep` 保留失敗檔案，`--retry` 覆寫已完成批次的 JSON。相同參數與目錄可續跑。更換測項、批次大小或環境時請用新目錄。`--limit 0` 可以送出目前版本完整清單，請依主機資源選擇批次大小。已列舉 3,229,764 例，完整清單未全數執行。程式依 QPA 與測例順序逐一檢核，排除原生未通過項目。每次交叉測試要求原生、兩份錄製時的讀回與兩個播放器的讀回完整一致。GraphicsFuzz 以 fence 後的映射記憶體為準，其他組以 invalidate 讀回為準，長度欄一併納入分組雜湊。不能以無錯誤退出當作位元驗證。

- [Vulkan 計算著色器 5 個批次](../reports/deqp-cs.md) 與 [GLES 3.1 計算的全部 195 例](../reports/gles-ssbo.md)使用各自的輸出觀測方法。
- [GLES 原始清單、分組執行](../reports/gles-coverage.md)、[重測](../reports/gles-recheck.md)與[影像驗證](../reports/gles-suite.md)保留不同環境及測項選擇。
- [SimpleDraw 改編程式](../tests/deqp1000/README.md)驗證原廠匯出的幀標記。原版 dEQP-VK blend 與此項分開計數。

### 全量 dEQP 執行

本輪自台灣時間 2026-12-22 05:42:46 起使用 Mesa 26.2.2（llvmpipe / lavapipe，LLVM 21.1.8）。[版本切換紀錄](../reports/deqp-mesa-transition.json) 列出 25.0.7 已完成的原生與交叉數量、批次數和驅動雜湊。總表包含兩個版本。舊版已通過原生、尚未做交叉驗證的案例，在交叉測試時使用新版原生觀測作為兩向讀回基準。

新版 lavapipe 會在 `vkCreateDevice` 啟用更多裝置功能。這輪使用 [Vulkan-Headers 1.4.355](https://github.com/KhronosGroup/Vulkan-Headers/tree/v1.4.355) 的 `include` 和同版 `registry/vk.xml` 產生錄製與播放程式。更換版本後請重新產生兩份 C++ 檔再編譯。僅升級執行時驅動會讓舊版產生器缺少部分 `pNext` 結構。

一般 MTK 錄製保留完整欄位。Vulkan 交叉測試使用 `MTK_FULL_PVR_2026_R2=1`，對原廠 2026 R2 無法載入的五種功能結構，沿用原廠只保留型別與後續鏈結的格式。這五種功能為 descriptor heap、device address commands、maintenance 11、multisampled render to swapchain 和 primitive restart index。讀回一致只驗證該案例的輸出，無法證明被省略的功能值一致。其他未知結構仍會中止錄放。

四個工作分開執行。先建立前述 Vulkan 清單，並以 [GLES 測試環境](../reports/gles-coverage.md)準備 `GLES_SUITE`。先啟動各 API 的原生工作，第一批摘要寫入後再啟動對應的跟隨程序。下列前四行各在一個終端執行，使用相同的絕對路徑及各自需要的 Vulkan 或 GLES 環境。

```bash
nice -n 15 python3 tests/vk_all.py "$WORK/catalog" --deqp "$DEQP" --data "$VK_DATA" --out "$WORK/fullvk" --batch 256 --timeout 300
nice -n 15 python3 tests/vk_all_cross.py "$WORK/fullvk" --deqp "$DEQP" --pvr "$PVR" --out "$WORK/fullvk-cross" --batch 1000 --bulk-work /dev/shm --jobs 4 --mtk-only-unimplemented --timeout 360 --follow
nice -n 15 python3 tests/gles_all.py "$GLES_SUITE" "$WORK/fullgles" --timeout 180
nice -n 15 python3 tests/gles_all_cross.py "$GLES_SUITE" "$PVR" "$WORK/fullgles" "$WORK/fullgles-cross" --follow
python3 tests/progress.py --scratch "$WORK" --write
```

Vulkan 交叉錄放用 `--batch 1000` 將相同家族、觀測和錄製設定相容的原生 Pass 合成一批。每批先取得同版原生讀回，再讓 PVR 和 MTK 各錄一次並交叉播放。每例分別核對讀回段數、長度和全部位元組。無讀回者不進入錄製。家族尾端、不同記憶體追蹤模式、特定 BDA 深度及須隔離的案例可能少於 1,000 筆。`--batch` 在 513 到 1,000 之間可跨原生檢查點，1 到 512 沿用單一檢查點的排程，預設為 48。

每例的 SHA-256 從該例第一段讀回開始重新計算。依原順序串接每段的 8 位元組小端序長度與完整內容。檢查點用 `native_sha256` 保存原生基準，`pvr_to_mtk` 和 `mtk_to_pvr` 各有 `capture_sha256`、`replay_sha256`。五份雜湊與位元組比對均相符才算雙向成功。可下載[正式首批 1,000 例逐例摘要](../reports/vk-batch1000-readbacks.json.gz)，按 `ordinal` 查看第 1 至 1,000 筆、按 `index` 回查原始目錄。不同案例可能產生相同輸出，案例識別仍用索引與完整名稱。

父程序持有輸出鎖，把已核對的結果依原索引寫回各個檢查點。只要能確定哪幾例不一致，就只重試那些案例。遇到整個程序失敗、輸出截斷或空間不足時，將未確認的案例二分重試。原批次索引與失敗資料留在 `$WORK/fullvk-cross/bulk-failures/`，不計入全量。若單例仍有問題，透過 `MTK_DEQP_PAUSE` 通知其他工作暫停。先寫入成功結果時，中間可能留有待驗索引。重啟時比對原生清單及已存索引，只補未完成的項目。

`--bulk-work /dev/shm` 將大批暫存錄檔放在獨立目錄，檢查點仍寫入 `--out`。一次只執行一個大批，額度為 2 GiB，並保留 1 GiB 可用空間。省略 `--bulk-work` 則沿用輸出目錄的暫存額度。合批耗時按各檢查點取得的結果筆數比例分攤，實際速度以日誌的經過時間為準。

`--jobs 4` 讓個別補驗和須隔離的案例最多四路並行。每個子程序各用一個暫存目錄，等待寫入的結果和執行中工作合計不超過 `2 × jobs` 批。單例共用 384 MiB 額度，先扣除現有輸出用量再均分。指定重試、大型影像複製、已配置空間超過 192 MiB 或可用空間低於 1,152 MiB 時，改為序列執行。平行錄檔超過個別額度時，先等其餘工作結束，再以序列額度重試。輸出目錄可用空間低於 768 MiB 時停止啟動新批次。

上例的 `--mtk-only-unimplemented` 可單獨驗證原廠未實作的 Vulkan 呼叫。原生通過且有讀回時，逐例檢查 MTK 錄製與自播的全部位元組，並核對完整播放紀錄裡的 `vkGetMemoryFdKHR` 或 `vkGetDescriptorSetLayoutSizeEXT`。三者相同才列入 `mtk_only`，另外統計，不增加雙向相同或單向數字。未出現指定呼叫的案例仍做雙向驗證。舊批次維持原判定，另行抽測不回填。

`binding_model.descriptorset_random.*` 會讀回整個配置區，包含測試未寫入的間隔。這組案例合批時，五個程序都設定 `LVP_POISON_MEMORY=true`，由 lavapipe 在配置記憶體時給予相同初值。保留所有未寫入的位元組，每列記錄初值設定和批次大小 `probe_batch_size`。單例沿用原本環境。見[千例合錄驗證](../reports/vk-batch1000.json)。

可能含有 inline uniform 範本的案例仍獨立錄製。PVRCarbon 2026 R2 錄製 `vkUpdateDescriptorSetWithTemplate` 時，部分 inline uniform 資料缺失，三個[單例對照](../reports/vk-inline-templates.json.gz)的原廠自播皆因 SIGSEGV 中止。啟用上述選項時，只有實際播放該呼叫並確認解碼 inline uniform 資料的對應案例才列入 MTK 自播。一般範本及未使用範本的案例仍須雙向相同。

`binding_model.descriptor_copy.compute.*` 的結果緩衝區有 256 位元組，著色器只寫入第一個 32 位元整數。合批時會重用未寫入的尾端。這組案例每例獨立啟動 dEQP，保留完整讀回比對。另將 `descriptor_combination.basic.descriptor_buffer_and_legacy_descriptor_in_command_buffer` 獨立錄放，核對三段各 64 位元組的結果與原廠自播，避免原廠中止播放時影響相鄰案例。

上述命令可續跑。每批保留壓縮後的結果，最後一行產生本機進度報告 `reports/progress.md`。驅動、壓力等排除類別與數量見該報告。原生非 Pass 或沒有可比較輸出的項目不能列為 bit-exact。修正 Vulkan 錄放後可用 `--retry-errors` 重跑錯誤。Mesa 原生 shader binary 可能使原廠播放器回報無法解析 SPIR-V，只有在原廠自錄自播出現相同訊息、讀回正確且無其他錯誤時才另外標記為已確認的原廠診斷。

GLES 全量工作按每個案例的實際讀回區域驗證。若原廠匯出整個 framebuffer，腳本依原生 `glReadPixels` 的座標擷取相同區域，保留整幀及該區域的雜湊。間接派送則比較完整的 SSBO。原廠錄製預設會把儲存緩衝區對齊調整成 256 bytes，本輪以 `PVRCARBON_align_recommended=false` 保留 llvmpipe 回報的 16 bytes。較早的[獨立 SSBO 測試](../reports/gles-ssbo.md)直接指定 16 bytes。兩輪採用不同的分批與觀測方式，逐例測試沒有讀回時，即使同名案例在專項批次有輸出，也不會補計為通過。

#### 逐圖 SHA-256

自台灣時間 2026-12-22 08:30:30 起，交叉測試從 Mesa 26.2.2 的實際讀回計算 `image_sha256`。每張圖只雜湊原始像素，保留像素格式、位元深度和讀回順序，不轉 PNG。相同內容的不同圖片仍依出現次序逐一比對。舊檢查點保留原資料，不補造逐圖證據。

- **Vulkan**　`binding_model.descriptorset_random` 的 [CTS 程式](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/binding_model/vktBindingDescriptorSetRandomTests.cpp#L3026-L3127) 先複製 8×8 的 R32_SINT 主圖，再將數量可變的 1×1 儲存影像依序複製到另一個緩衝區。觀測層從 `vkCmdCopyImageToBuffer` 取得每張圖的尺寸和偏移，讀回時核對最後三段的版面。中間的描述元緩衝區會單獨比對。主圖的 64 個像素通過時均為 1，因此不同案例可能有相同的主圖雜湊。另見[逐圖紀錄，1,000 例](../reports/vk-images1000.json.gz)。
- **Vulkan 各階段**　雙向核對 `native`、`pvr`、`mtkplay`、`mtk`、`pvrplay`，僅 MTK 核對 `native`、`mtk`、`mtkself`。新案例另記錄 `range_sha256`，每個完整讀回區段各一份。其他 Vulkan 測試若沒有明確影像邊界，只計讀回區段。觀測範圍限於 dEQP 讀回，未擷取每個繪製指令後的暫存附件。
- **GLES**　按 `glReadPixels` 讀回的矩形、格式與位元組數逐張處理。核對 `reference`、`mtk_play`、`mtk_live`、`pvr_play` 四個可取得像素的階段。混合讀回的 SSBO 等映射區段只用於推算下一個影像的偏移，仍比對完整資料。原廠輸出全幀時，保留全幀雜湊，再擷取原生矩形逐圖比對。見 [GLES 第 403 批](../reports/gles-images403.json.gz)。

#### 每半小時進度報告

在同一工作區執行 `python3 tests/deqp_report.py --scratch "$WORK"` 檢查預覽。加上 `--write` 會更新 [handoff.md](../handoff.md) 的進度表及 [deqp-resumed.json](../reports/deqp-resumed.json)。每次正式回報只寫入一次，程式會根據上次寫入的快照計算增量。另行維護的修正說明放在交接紀錄的 `<!-- deqp-report-end -->` 標記下方。

程式對照四份摘要、交叉批次及目前執行中的程序。它核對通過案例的原生和交叉讀回雜湊，另外列出原廠錄製及播放錯誤、無讀回、驅動計時及待查差異。若批次與摘要正在先後發布，會重新取樣。持續不同時保留上次報告並檢查日誌。報告程式只讀取執行資料，排程另負責回報、處理差異與推送到 GitHub。

#### GLES 3.1 幾何與細分著色器

`dEQP-GLES31.functional.shaders` 包含使用 `#version 320 es` 的測項。Mesa 25.0.7 隱藏 `draw_buffers_indexed` 或 `primitive_bounding_box` 的 OES、EXT 擴充後，只提供 GLSL ES 3.10。這組測項的觀測、錄製和播放都保留原生擴充。獨立的 `dEQP-GLES31.functional.compute` 仍使用原有 GLES 3.1 設定。

首個中斷位置是 `dEQP-GLES31.functional.shaders.builtin_functions.common.abs.float_lowp_geometry`。原批次的三次編譯均失敗。舊設定單獨重跑幾何測項時也遇到 SIGSEGV，細分測項的 QPA 明確記載不支援 GLSL ES 3.20。恢復原生設定後，原廠檔在 MTK 的 `glCreateShader`（`0x0200001a`）被拒。修正後可處理幾何、細分控制與細分求值階段。錄製器另支援 `GL_PATCHES`、`glPatchParameteri` 的核心、EXT 和 OES 入口，以及圖形程式讀取的 SSBO。錄檔保留映射指令，實際輸出只寫入獨立比對檔。

重現時先執行 `make gles`。在相同環境以 `tests/gles_all_cross.py` 逐例錄放。選用 `dEQP-GLES31.functional.shaders.builtin_functions.common.abs.` 下的 `{float,vec2,vec3,vec4}_{lowp,mediump,highp}_{geometry,tess_control,tess_eval,compute}`，共 48 例。細分求值的 `float_lowp` 需要先設定每個 patch 有 2 個頂點，繪製後還原為 3。漏記時，反向播放的 100 筆輸出從第 67 筆起未正確寫入。驗證時逐例比對原生、MTK 錄製、兩向交叉播放及 MTK 自播的完整讀回，包含資料型別、長度和適用的矩形。[48 例及原批次重測證據](../reports/gles31-shader-stages.json.gz)每個播放方向合計 58,800 bytes。獨立測試不另計入全量報告。

#### GLES 3.1 細分狀態查詢

`dEQP-GLES31.functional.tessellation` 同樣保留原生 Mesa 擴充。`state_query.max_patch_vertices` 的原廠檔要求以 `glGetInteger64v` 查詢 `GL_MAX_PATCH_VERTICES`。播放器對細分階段的純量限制、patch 頂點數與 primitive restart 支援狀態要求單一 64 位元結果，並比對驅動回傳的完整值。輸出長度錯誤、查詢失敗或高位元不同都會報錯。`state_query.is_per_patch` 需要在連結前設定 `GL_PROGRAM_SEPARABLE`，錄製和播放都補上了 `glProgramParameteri`，播放時以本機的程式 ID 執行。

重跑上述群組的 37 例 `state_query`、9 例 `tesscoord` 和 4 例 `winding`，逐例和全量批次核對。[50 例核對紀錄](../reports/gles31-tessellation.json.gz)中，前 46 例均沒有可比對的影像或緩衝區讀回，保留為 `NoReference`。4 例繞序測試共 8 張影像，兩個方向的讀回都符合原生值。

#### GLES 3.1 影像讀寫與紋理上傳

`image_load_store`、`synchronization` 和 `geometry_shading` 的交叉測試保留 Mesa 原生擴充。三組首例在停用擴充時都曾由 QPA 回報 GLSL ES 3.20 不可用。使用上方的 GLES 全量環境，從 `dEQP-GLES31.functional` 選取下列測項逐例測試。核對原生、MTK 錄製、兩向播放的讀回，另比較 MTK 自播與原廠播放同一份 MTK 錄檔的所有輸出。[獨立結果及第 46 批重試](../reports/gles31-image-uploads.json.gz)不增加全量統計。

- `image_load_store.2d.store`、`image_load_store.2d.load_store` 各 13 種格式，每例核對 65,536 bytes SSBO。後者有 5 種格式原先在錄製時拒絕帶符號整數上傳。
- `synchronization.in_invocation.image_write_read` 上傳 256 × 2048 個 `GL_RED_INTEGER`、`GL_INT` 紋素，合計 2,097,152 bytes。核對 262,144 bytes SSBO。
- `texture.filtering.cube_array.formats` 每種格式各選基本的 `_nearest`，共 12 例。整個立方體陣列要求寬高相等，層數為 6 的倍數。子區域可單獨更新一層。逐張核對 288 張影像的原生矩形，另比對兩個播放器的完整影像。
- `geometry_shading.query` 的 14 例 `max_*` 與 `layer_provoking_vertex` 核對純量狀態。這些測例沒有影像或緩衝區讀回，均列為 `NoReference`。

#### GLES 3.1 模板紋理

逐例測試 `dEQP-GLES31.functional.stencil_texturing` 下的 9 例 `format`、4 例 `render` 與 `misc.base_level`。第 48 批的 `format.depth32f_stencil8_2d_array` 使用 `glTexStorage3DEXT` 配置 41 × 13 × 7 的紋理，再用 `glTexSubImage3D` 上傳。錄製器保留 EXT 封包 `0x21f`，播放器與核心封包 `0xdc` 共用深度及 mip 層數檢查。陣列層數不參與 mip 層數計算。另核對 `GL_STENCIL_INDEX` 搭配 `GL_UNSIGNED_BYTE` 的單位元組上傳和解包對齊。

以原生讀回為準，比對 MTK 錄製時的輸出、原廠錄至 MTK 播、MTK 錄至原廠播及 MTK 自播。陣列每例應有 7 筆 RGBA32UI 讀回，每筆 8,528 bytes。其餘測項各有 1 筆。使用 `MTKCarbon play` 單獨驗證時，`--frames` 取該例讀回筆數。[14 例逐案核對](../reports/gles31-stencil-texturing.json.gz)涵蓋 32 筆讀回，每個方向共 2,282,368 bytes。獨立測試不累加到全量統計。

#### GLES 3.1 布林與整數狀態查詢

使用 `zcat "$WORK/fullgles/pass.txt.gz" | grep -E '^dEQP-GLES31\.functional\.state_query\.(boolean|integer)\..*_getinteger64$'` 選取本次測試名單。每例以原廠錄製兩次，分別回放修正前後的檔案，核對每次 `glGetInteger64v` 的結果和下一個封包位置。僅依 GL 狀態的規格決定輸出長度。物件綁定需先按類別轉換為播放端編號。特別注意 `GL_TEXTURE_BINDING_BUFFER` 回傳紋理編號，`GL_TEXTURE_BUFFER_BINDING` 回傳緩衝區編號。

[獨立對照](../reports/gles31-state64.json.gz)有 111 例，每輪 140 次查詢。修正前有 66 例遇到不支援的狀態。修正後兩輪均能播完所有指令。這些測項沒有可比的影像或緩衝區，MTK 錄製端也沒有完整影格，均列為 `NoReference`。

#### GLES 讀回比對

針對 GLES3 `functional.pbo.renderbuffer` 的浮點與整數讀回，測項先將影像寫入像素緩衝區（PBO），再直接讀取同一區域。MTKCarbon 播放時檢查兩次讀取的格式、範圍、讀取目標與原始位元組。原生和原廠播放另存映射內容的 SHA-256，必須與直接讀回相符。這一對讀取只計一張影像。支援範圍為偏移量零、各行緊密排列且有直接讀回可核對的路徑。

GLES3 `vertex_array_objects.diff_integer` 的四次讀回要分別保留順序。這個測項讀取已啟用的頂點陣列，即使漏掉目前的整數屬性值，畫面仍可能相同。額外測試停用陣列，讓頂點著色器從 `glVertexAttribI4i`、`I4ui`、`I4iv`、`I4uiv` 各取一個分量。此環境中原廠自錄自播得到 RGBA8 `(11, 22, 0, 0)`，原生值為 `(11, 22, 33, 244)`。MTKCarbon 播放時解析四種格式，錄製時用等價的純量指令寫出向量，完整保留每個 32 位元分量。兩個交叉方向都必須與原生資料逐位元相同。這個額外測試不列入 dEQP 總數。

### GLES 大型頂點與索引陣列

用 `dEQP-GLES3.functional.instanced.draw_arrays_instanced.instance_id.1_instances` 及對應的 `draw_elements_instanced` 案例驗證錄製器。兩例各送出 96,774 個元素。索引型別為 16 位元時，每個索引值可表示的範圍與索引總數分開檢查。直接繪製與用戶端陣列共用 1,000,000 個元素的上限，每個用戶端屬性保留 16 MiB 跨度限制。重測時也涵蓋兩種繪製的 `attribute_divisor.4_instances` 和 `mixed.20_instances`。以各例原生讀回區域逐位元比對兩個錄放方向。

### GLES3 Transform feedback

對 `dEQP-GLES3.functional.transform_feedback.*`，兩個方向都必須重現影像及回饋緩衝區的讀回。測試程式以 `MTK_GLES_TF` 指定獨立觀測檔。原生、MTK 播放、MTK 錄製與 PVR 播放各自從實際的 `GL_MAP_READ_BIT` 映射取值。每筆先寫入兩個小端序 64 位元整數表示 offset 與 length，再寫入 length 個位元組。比對完整紀錄流，包含順序、範圍與資料。沒有紀錄、長度不完整或內容不同都不能通過。這些觀測檔獨立於 `.pvrcbn`。

首例 `position.points_separate` 有 20 次影像讀回，以及 10 次共 18,608 bytes 的緩衝區讀回。修復前雙向皆失敗，正式重測兩者皆逐位元一致。另抽測 8 個子群共 12 例，包含首例，合計 240 次影像和 200 次緩衝區讀回。詳見[修復與抽測紀錄](../reports/gles-transform-feedback.json.gz)。全量報告只計正式檢查點。

### GLES3 程式二進位檔

PVRCarbon 0.17 預設關閉二進位著色器支援。在 `dEQP-GLES3.functional.shader_api.program_binary.*` 下，`tests/gles_coverage.py` 只替原廠錄製程序設定 `PVRCARBON_disable_binary_shaders=false`。以 Mesa 測試首例時，`GL_NUM_PROGRAM_BINARY_FORMATS` 由 0 恢復為 1，原廠錄製的 dEQP 結果由 `NotSupported` 變成 `Pass`。

播放時逐位元組核對 Mesa 匯出的程式二進位檔，重新載入後比對 uniform 值。14 例均未產生影像或運算緩衝區讀回，維持 `NoReference`，不計入雙向通過。另以 transform feedback、實例繪製和 primitive restart 各一例確認既有雙向輸出。詳見[重測與獨立對照紀錄](../reports/gles-program-binary.json.gz)。

### GLES3 多重取樣

在 `dEQP-GLES3.functional.multisample.*` 中，透過 `libGLESv2` 直接觀察原廠播放時的 `glReadPixels`。首例 `fbo_4_samples.num_samples_polygon` 從 512×512 的 FBO 讀取左下角位於 (76, 151) 的 256×256 區域。僅在交換時觀察整張畫面會錯過實際讀回區域。

觀察器另存每次讀回方式、來源尺寸及像素格式，與錄檔分開。多重取樣要求直接讀回，原生與原廠播放的讀回矩形、來源尺寸、格式和順序都要相同。其他群組若只取得整張交換畫面，必須先確認來源尺寸與格式相符，再按原生座標逐列取出資料。資料有截斷或多餘位元組時，驗證失敗。兩個方向仍逐位元組比對原生結果。

首例保留原先的 SHA-256 和矩形，正式重測雙向逐位元相符。獨立重測包含 `fbo_4_samples` 全部 16 例和 `fbo_max_samples.num_samples_polygon`，共 162 張影像，另測 3 個其他群組的對照案例。詳見[多重取樣修復與重測紀錄](../reports/gles-multisample.json.gz)。獨立重測不另加到正式進度。

### GLES3 各繪圖緩衝區的混色與色彩遮罩

在 Mesa llvmpipe 25.0.7 和 PVRCarbon 0.17 下，先確認 `GLES_SUITE` 與 `PVR` 的路徑，再用新目錄重測 76 例。

```bash
make gles
python3 tests/gles_coverage.py "$GLES_SUITE" "$PVR" "$WORK/indexed" \
  --prefix dEQP-GLES3.functional.draw_buffers_indexed --all \
  --jobs 3 --timeout 180 --cross-timeout 180
```

修正前，原廠錄製 → MTK 播放的 76 例都在解碼時停止。MTK 錄製 → 原廠播放有 42 例相同，另 34 例讀回不同。錄製器現在依呼叫順序保存全域和個別緩衝區設定。原廠播放器遇到 `glEnableiOES` 時會回報 `Unimplemented`，因此錄製器將等價的 OES、EXT 呼叫寫成核心指令。播放器接受這三種編碼，並處理 `glBlendBarrierKHR` 與不含陣列的 `glDrawBuffers(0, NULL)`。

修正後 76 例雙向逐位元相同。每方向比對 302 次讀回，共 13,107,200 bytes，包含 136 次 RGBA8、84 次 RGBA32I 與 82 次 RGBA32UI。[逐例紀錄](../reports/gles-draw-buffers-indexed.json.gz)保留修正前後的原生雜湊、讀回區域與兩方向結果。這是獨立重測，未另加到全量進度。

### GLES3 像素列間距與起點

在建置 `fbae0b1d27646dd8`，`read_pixels.rowlength.rgba_ubyte_17` 已從無讀回改為雙向逐位元相同。dEQP 從原點讀取 13×13 RGBA8，設定一列的儲存空間為 17 個像素。相鄰兩列起點相隔 68 bytes，每列有效資料為 52 bytes，共 676 bytes。這個案例先前缺少讀回是觀察器拒絕非零列長造成的。

錄製和播放依 `GL_PACK_ALIGNMENT`、`GL_PACK_ROW_LENGTH`、`GL_PACK_SKIP_ROWS` 與 `GL_PACK_SKIP_PIXELS` 計算第一個像素位置及列間距，逐列比對所有寫入的像素位元組。列間未寫入的空白不算像素。原廠播放時直接觀察實際讀回。整數與浮點數格式另用獨立觀察器核對資料和區域。

修復前原始批次與正式重測保存在 `fullgles-cross/retries/1797767708143321813/`。另驗 10 個讀回案例、2 個多重取樣案例、Transform Feedback 和 PBO 各 1 例，皆雙向相同。詳見[修復與獨立重測報告](../reports/gles-rowlength.json.gz)，獨立結果不重複計入進度。

### GLES3 狀態查詢

建置 `0966604ffff38715` 解決 `state_query.boolean.primitive_restart_fixed_index_getinteger64` 的播放錯誤。重測核對實際狀態，無影像或緩衝區讀回，維持 `NoReference`。原始檢查點及重測保存在 `fullgles-cross/retries/1797768750055349386/`。

原廠錄製預設隱藏 `GL_OES_get_program_binary`。本機 Mesa 原有 154 個擴充及一種程式二進位格式，使用原廠預設值後分別變成 153 和 0。除前述程式二進位測項外，原廠錄製 `state_query.integers.num_extensions_*`、`state_query.integers.program_binary_formats_*` 和 `state_query.string.extensions` 時亦設定 `PVRCARBON_disable_binary_shaders=false`，經核對擴充清單與本機完全相同。

獨立測試中，兩個 `buffer_access_flags` 案例各有四次 16 bytes 的真實讀取映射。dEQP 使用 `glBufferData` 的空資料指標配置儲存空間，當次 Mesa 回傳的零值沒有跨驅動保證。除了核對讀回位元組，還要核對 68 次映射的目標、偏移、長度與實際存取旗標。這兩例檢查緩衝區狀態，不代表著色器計算結果。純寫入映射不產生讀回。

[查詢重測紀錄](../reports/gles-state-query.json.gz) 中的 `development_probes` 保存診斷期間各次嘗試，`independent_check` 為修復後獨立驗證。只有正式檢查點計入進度。

### Mesa 單次繪製的 5 秒上限

Vulkan 和 GLES 的原生篩選程序透過管線讀取 Mesa Gallium trace。每次收到 `pipe_context.draw_vbo` 的完整參數後，只有直接繪製（`indirect = NULL` 且 `num_draws = 1`）才啟動獨立計時。計時範圍是 Mesa 執行這次呼叫的實際經過時間，可能含驅動在呼叫內的即時編譯。這個數字無法代表非同步 GPU 的執行時間。

單次呼叫超過 5 秒仍未返回，且能從 QPA 確認當前測項時，程序會中止該批，保留前面已完成的結果，並將尚未開始的測項重新排入。中止的測項以 `SlowTimeout` 另列，記下呼叫編號與經過的奈秒數，排除於 Pass、完整 QPA 及雙向 bit-exact 統計之外。

初始化、多次繪製的累積時間、間接或多重繪製、compute dispatch、等待佇列、錄放及比對耗時均不觸發此規則。若缺少可辨識的繪製事件，不從整例 `TestDuration` 推算。原有批次 `--timeout` 只用於偵測程序中斷，不能據此標記為 `SlowTimeout`。已存檔的舊結果維持原分類。

#### Mesa 25.0.7 的 sparse descriptor 追蹤限制

在 Vulkan 原生篩選中，`binding_model.descriptor_buffer` 下的 `sparse_binding_buffer` 和 `sparse_residency_buffer` 會用到空尺寸的映射。Gallium trace 在解除映射時仍嘗試複製資料，導致程序收到 SIGSEGV。[原始中斷、對照測試及單例重測](../reports/vk-sparse-trace.json.gz) 保留正式批次與診斷結果。索引 4876 的 compute dispatch 已完成，最後未結束的追蹤事件是大小為 0 的 `buffer_subdata`。

這兩類原生測項獨立分批，每批最多 32 例，子程序不啟用 Gallium trace。測試程序以單調時鐘輪詢逐例寫出的 QPA，`qpa_upper_ns` 依完成順序保存每例經過時間的保守上界，包含輪詢誤差，首例也包含啟動耗時。上界在 5 秒內可排除該例有單次繪製超時。上界超過 5 秒時，無法據此確認單次 draw 的耗時，也不會因此中止或跳過。其他原生批次的直接繪製計時維持不變。原生 Pass 仍須等待雙向實際讀回的 SHA-256 比對。

#### Vulkan 最大稀疏緩衝區

`dEQP-VK.api.buffer.basic.max_size_sparse` 在 Mesa 25.0.7 啟用 Gallium trace 時，整批與單例重測都收到 SIGSEGV。關閉追蹤的單例對照通過。此例只建立、查詢和銷毀緩衝區，見[對應版本的 testLargeBuffer](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/api/vktApiBufferTests.cpp#L680-L726)。

原生工作對這個完整測項名稱沿用 QPA 時間上界，前後項目仍使用原本的繪製監測。保留暫停記號並在原生指令加上 `--retry-incomplete`，即可在不送出新案例的情況下重測中斷項目。[重測與三次獨立對照](../reports/vk-max-size-sparse.json)皆取得原生 Pass。觀測器沒有取得讀回，分類為 `no_readback`，不計入雙向成功。

#### Vulkan 稀疏緩衝區繫結

在 `dEQP-VK.api.buffer.suballocation.index.create.*` 的單例對照中，四個稀疏繫結變體在啟用 Gallium trace 時均收到 SIGBUS，停用後均取得原生 Pass。`zero` 在兩種設定下都通過。原生批次只對這個 suballocation 群組下的 `create.binding`、`create.binding_aliased`、`create.binding_residency` 與 `create.binding_residency_aliased` 改用 QPA 時間上界。非稀疏的 `create.zero` 照常追蹤。五例均無讀回，見[原始結果與重測紀錄](../reports/vk-sparse-buffer-creation.json)。

#### Vulkan 稀疏緩衝區記憶體需求

`dEQP-VK.api.buffer_memory_requirements` 的四種 `create_sparse_binding` 旗標組合，在啟用 Gallium trace 時各有一例可重現 SIGBUS。這四組的原生篩選沿用 QPA 時間上界，`create_no_flags` 和 `create_protected` 維持追蹤。索引 3394 單獨重測取得 Pass。四組共 160 例中有 128 例 Pass、32 例 NotSupported。四個原始故障案例重測皆無讀回，不計入雙向成功。詳見[單例對照與分批結果](../reports/vk-sparse-requirements.json.gz)。

#### Vulkan 描述元集和外部記憶體的原生監測

[這版 CTS 的描述元集重置測試](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/api/vktApiDescriptorPoolTests.cpp)在兩個長測項中各配置 4,096 × 2,048 個描述元集，沒有繪製。啟用 Gallium trace 後，`repeated_free_reset_long` 花 280.344 秒，後面的 `repeated_reset_long` 遇到整批 300 秒上限。使用 QPA 計時的獨立測試各花 45.799 和 39.943 秒。兩個短測項保留直接追蹤。四例都無可比讀回。

對 `dEQP-VK.api.external.memory.opaque_fd` 的 42 個符合條件測項分別開關追蹤。匯入記憶體的 36 例只有在啟用追蹤時收到 SIGSEGV。另 6 例 `maintenance5` 和 `export_multiple_times` 在兩種設定下都通過，保留追蹤。只有受影響的組合改用 QPA 計時。原生工作以 `--retry-incomplete` 重跑中斷測項，全量 42 例均取得原生 Pass。詳見[逐案對照及重測](../reports/vk-native-pool-fd.json)。

#### Vulkan 外部記憶體錄放

使用相同 CTS、Mesa lavapipe 25.0.7 和 PVRCarbon 2026 R2。以 `make native/libfull.so native/mtk-full` 重建。用 `tests/vk_all_cross.py` 的原生 Pass 清單執行交叉錄放。`tests/repair_status.py` 的 `FD_CASES` 列出 10 個獨立測項，涵蓋 dedicated 和 suballocated 的 `dup`、`dup2`、`dup3`、`import_twice`、`send_over_socket`。[CTS 的原始碼](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/api/vktApiExternalMemoryTests.cpp)會經匯入記憶體寫入，再從另一份映射核對內容。

原廠檔案曾在 MTK 播放的 `0x04000115` 停止。MTK 錄製曾遇到不支援的外部記憶體 `pNext`。錄製器現已支援外部緩衝區查詢、FD 匯出及匯入鏈，也會忽略 exclusive buffer 不使用的 queue family 陣列。播放器只處理 Linux `OPAQUE_FD`，以錄檔內的數字查找播放期間實際匯出的記憶體。當 `dup` 或透過 socket 傳送的動作沒有記錄，且找不到對應編號時，只有同一裝置仍有唯一可判定的來源配置才可匯入。多個可能來源、已釋放的來源或不支援的類型都會報錯。

[獨立重測](../reports/vk-opaque-fd.json)包含 24 筆讀回，含長度欄位共 24,768 bytes。兩種錄製、原廠錄至 MTK 播及 MTK 自播與原生一致。MTK 檔在原廠播到第 57 個呼叫、原廠自播到第 60 個呼叫時均回報 `vkGetMemoryFdKHR` 未實作。兩者在建立裝置前相差三個帶有不支援輸出鏈的裝置查詢。測試以單例核對原廠對兩份檔案的錯誤、讀檔狀態、原生與兩份錄製的讀回，以及 MTK 播放的完整 SHA-256。已確認的原廠播放限制保留為單向 `cross_error`。沒有使用忽略錯誤的播放器選項。全量工作只計入各自正式發布的批次。

#### Vulkan 多重採樣影像解析

使用 `make native/libfull.so native/mtk-full` 重建錄製器與播放器。兩者共用的 `native/opcodes.json` 將核心 `vkCmdResolveImage` 對應至 `0x0400007a`。原先只支援 `vkCmdResolveImage2`。在原檢查點重測時，對 `tests/vk_all_cross.py` 加上 `--retry-errors --retry-only --retry-prefix dEQP-VK.api.copy_and_blit.core.resolve_image.`，保留其他群組的單向結果。

在原批次 `00173272` 的首例，未記錄解析指令時仍可能得到相同讀回。因此另比對兩份錄檔的影像 layout、區域數目及每筆 68 bytes 的 `VkImageResolve`。首例有兩個區域。`make test` 以替代驅動核對兩筆區域的實際序列化內容。[11 例重測](../reports/vk-resolve-regions.json.gz)的 13 筆區域都相同。兩種錄製、兩向交叉播放及 MTK 自播逐位元組符合原生結果，每方向共 8,671,232 bytes，另比對 11 個各 8 bytes 的長度欄位。

#### Vulkan 複製後使用影像

批次 `00173528` 的第 1 例單獨執行時通過。觀測器在第 46 例 `use_after_copy.a1r5g5b5_unorm_pack16.transfer_dst_optimal.1024x1024x2_color_att_flag` 才停止。兩層 RGBA32F 各 16 MiB，單次讀回需 32 MiB，仍必須完全落在映射範圍內。交叉工作將這組 1024 × 1024 測項逐例執行。MSAA 單例的錄檔、解壓資料及讀回曾共用 893 MiB 暫存，因此大型單例上限調為 1,280 MiB，仍受剩餘空間檢查限制。其他測項沿用原本上限。

錄放支援 `vkGetPhysicalDeviceFormatProperties2`（`0x04000119`）及其 `VkFormatProperties3` 輸出鏈。曾在兩次提交間將裝置仍在更新的影像內容當成主機寫入，導致播放時覆蓋影像。對以 `UNDEFINED` 起始、使用 optimal tiling、從零偏移占滿獨立配置的影像，錄製器不再於提交或解除映射時自動擷取其內容。保留顯式 flush、invalidate 和一般緩衝區追蹤。這項處理只適用於已追蹤的繫結，排除 alias、sparse 和 disjoint 影像。使用 `make test` 檢查獨立配置、子配置、共享配置、顯式上傳與銷毀後的處理。

[原批次及獨立核對](../reports/vk-copy-image-mapping.json.gz)保留 48 例的原生雜湊、讀回次數和 5 個單例的兩向與 MTK 自播結果。全量統計只計入原批次。

#### X8_D24 三維影像複製

在 Mesa 25.0.7 lavapipe 上，`copy_commands2.image_to_image.all_formats.depth_stencil.3d_to_3d` 的四種 X8_D24 布局單例重測各兩輪。每次原生與錄製的 16,384 bytes 讀回有兩個 X8 位元組不同。各次錄製與其交叉播放均相同。24 位元深度值在所有測試中都一致。

`tests/vk_all_cross.py` 對此組沿用其他 X8_D24 影像複製的配置。在各個獨立的原生、錄製及播放程序設定 `MALLOC_PERTURB_=42` 與 `GLIBC_TUNABLES=glibc.malloc.tcache_count=0`，避免重用未初始化的主機記憶體。新舊環境的 X8 內容不同，保留舊雜湊和重測資料。通過條件仍比對長度及全部原始位元組，包含 X8。兩輪共 8 例通過，另 8 例 core 和 dedicated_allocation 對照也通過。個別測試不另計入總數。見[原批次與 24 次對照](../reports/vk-x8-3d.json)。

### 修復後再進入下一輪

這個工作區的四個程序共用 `MTK_DEQP_PAUSE` 所指的檔案。發現新差異或錄放錯誤後，各程序會在當前測項或批次存檔後停止送件。排程確認 `regression_phase.py` 回傳 `deqp`、四個鎖均可取得後，才清除該次暫停記號並續跑。獨立重測不受這個記號影響。

先停止送出新測例，以相同的環境、裝置及 dEQP 版本指定原有的輸入和輸出目錄。以下命令僅重測已知錯誤與差異，在原有檢查點保留舊結果。不搭配 `--follow`。

```bash
python3 tests/vk_all_cross.py "$WORK/fullvk" --deqp "$DEQP" --pvr "$PVR" --out "$WORK/fullvk-cross" --retry-only --retry-mismatches --retry-batch 1
python3 tests/gles_all_cross.py "$GLES_SUITE" "$PVR" "$WORK/fullgles" "$WORK/fullgles-cross" --retry-only
python3 tests/regression_phase.py "$WORK" --current-run
```

GLES 會在 `fullgles-cross/retries/` 保存原批次及各次嘗試。已有參考值時，重測必須保持原生 SHA-256、區域、長度資訊及讀回格式。只做查詢且無原生讀回時，解碼錯誤仍會觸發修復，修好後也不計入雙向成功。Vulkan 如需重測技術錯誤，可另選 `--retry-errors`，但會包含原廠無法錄製的四個驅動測試。

新工作區使用 `--current-run`，核對當前的四份進度摘要和已發布的 Vulkan API 交叉批次。它檢查重複名稱、索引、統計數量和雙向讀回雜湊。若在批次與摘要先後寫入期間看到數量不符，等該批次發布完再查。四個原廠錄製失敗的驅動測試仍列在 `cross_error`，只有符合下述已知診斷、原生 Pass、且 MTK 錄製與原廠回放均符合原生讀回時，才能繼續。其他新錯誤會阻擋下一階段。歷史工作區須保留完整 3,025 例修復清單，使用 `python3 tests/repair_status.py "$WORK/fullvk-cross" --write` 產生歷史報告，並用不含 `--current-run` 的原指令核對。兩種檢查都不會把歷史通過數加到新進度。

發現待修項目會回報 `repair`，修復後尚有測例待跑時為 `deqp`。待所有原生與交叉工作結束且沒有待修正的差異，才會回報 `benchmark`。完整回歸屆時在新目錄依次執行 benchmark 和 Sascha。暫停 dEQP 期間的 Sascha 錄檔大小實驗單獨記錄。以往報告只供核對，不作本次新結果。

Vulkan 主要命令緩衝區會忽略 `pInheritanceInfo`。錄製器保留原本傳給驅動的參數，保存時移除被忽略的指標。次級命令緩衝區照常處理。四個驅動測例觸發原廠的無效指標診斷或錄製程序中止，保留完整的原廠錯誤和反向成功紀錄。另有 12 個 X8_D24 blit 先前合批執行時各次原生讀回不穩定，改為獨立執行後，兩輪皆逐位元相同，連 X8 也原樣比對。見[重複驗證](../reports/vk-repair-x8.json)。

### 每秒一幀，取樣一分鐘

五個工作負載均使用動畫時間第 0–59 秒，各 60 幀。每個方向共 300 幀，均逐位元相同。公開測試步驟見 [Aztec](../reports/aztec60.md) 與 [Manhattan 3.0、3.1](../reports/manhattan.md)。

### 連續 60 幀

vkmark 請先以 `tests/headless-workloads.sh` 建置，之後執行 `python3 tests/vkmark60.py /path/to/headless-workloads "$WORK/vkmark"`。各項均以單份連續錄檔進行回放。不同場景的初始等待次數及讀回格式不一致，直接重播時必須使用對應設定。

```bash
python3 tests/sequences.py --iv "$IV_RUN" --snl "$SNL_RUN" --v4 "$V4_RUN" \
  --v6 "$V6_RUN" --vkmark "$WORK/vkmark" --batch "$WORK/blend" \
  --simple "$SIMPLEDRAW_RUN" --gles "$GLES_SUITE_RUN" "$WORK/sequences.html"
```

可省略未產生的場景。預覽圖不參與判定，每個方向以各自原始位元組計算差異。

## 早期實驗與特定模式

以下是舊版範例的重現方法，包含需要原始程式協助的測試。現行獨立錄放另見上節。

## 獨立模式的 148 次回歸

準備 VK-GL-CTS 的 `deqp-vk` 與資源。本次版本 `c9056165c920332b4a208142a567b50b7fe3ed51`。`tests/headless-workloads.sh` 另下載固定版本的 Sascha 和 vkmark，依賴 C++20、Meson、Ninja、GLM、Assimp、Vulkan 開發檔、curl 等。設定 PVR 時此腳本還會建立額外的原廠對照。

```bash
export DEQP=/opt/deqp/deqp-vk
bash tests/headless-workloads.sh "$WORK/headless"
export SASCHA="$WORK/headless/computeheadless"
export VKMARK="$WORK/headless/build/src/vkmark"
export VKMARK_WINDOW_SYSTEM_DIR="$WORK/headless/build/src"
export VKMARK_DATA_DIR="$WORK/headless/vkmark/data"
python3 tests/regression.py "$WORK/independent"
```

報告輸出於 `$WORK/independent/report.json`。dEQP 必須有指定測試的 QPA Pass，且兩邊讀回值皆需正確。額外研究用的 `bash tests/record_deqp.sh "$PVR" "$DEQP" "$WORK/controls"` 會產生八組原廠錄製、匯出與自播結果，其中也有尚未支援的工作。

## Sascha 的獨立 triangle 與全套回歸

建置使用 CMake、Ninja、GLM、Vulkan headers、curl 等，會下載 GitHub 的範例及 183 個經 Git blob ID 核對的素材。`setup-shot.sh` 將 LunarG 截圖 layer 解到指定目錄，無需全域安裝。`SHOT` 請使用絕對路徑。

```bash
bash tests/build_sascha.sh "$WORK/suite"
export BIN="$WORK/suite/build/bin"
export SHOT="$WORK/shot"
bash tests/setup-shot.sh "$SHOT"
python3 tests/regression_triangle.py "$BIN" "$WORK/triangle"

./MTKCarbon record --profile triangle -o "$WORK/direct.pvrcbn" -- \
  "$BIN/triangle" -b -bw 0 -bfs 1 -w 160 -h 90 </dev/null
./MTKCarbon play "$WORK/direct.pvrcbn" -o "$WORK/direct.rgba"
```

`regression_triangle.py` 的一般跨工具兩方向與 148 次基本回歸合計 150 次。另以 `MTK_TRIANGLE_DROP_DRAW=1` 在 MTK 錄製時令實際提交的 indexCount 與寫出的 indexCount 同為 0。設定 `SHOT` 時還會執行另一個有基準檔的差分實驗。

以下三個階段執行完整的 101 例。第一階段只跑原廠 Recorder 和原廠 Player 取得基準，第二階段需要基準成功才執行兩方向的原始碼輔助測試。相同資料夾有結果的階段會跳過。變更版本後請使用新資料夾。`--only triangle meshshader` 可縮小前兩個階段的範圍。summary 會列出所有案例，缺少資料或未執行第二階段時回傳非零值。檢查回歸時應查看 CSV 的 blocked、mismatch 與 commands_only，不能只看程式結束碼。

```bash
export RUN="$WORK/first-frame"
python3 tests/sascha_suite.py reference "$BIN" "$RUN" --jobs 2
python3 tests/sascha_suite.py cross "$BIN" "$RUN" --jobs 2
python3 tests/sascha_suite.py summary "$BIN" "$RUN"
python3 tests/check_operands.py "$RUN"
python3 tests/check_blocked.py "$BIN" "$RUN" "$WORK/blocked"
```

`check_operands.py` 比對支援的參數，不含原始 GPU 位址及 handles。`check_blocked.py` 重跑本次 10 個無法建立對照的範例並分開記錄原生和原廠的結束狀態。

下面示範如何把既有錄檔中的一個繪圖數量改為 0。第二步沒有使用 `--drop-draw`。播放時須讀取第一步新寫入的檔案才會得到空畫面。第三步則完全不用原始程式。

```bash
"$MTK" sascha record "$RUN/triangle/reference.pvrcbn" --shot "$SHOT" \
  --drop-draw -o "$WORK/delta.pvrcbn" -- "$BIN/triangle" -b -bw 0 -bfs 1 -w 160 -h 90
"$MTK" sascha play "$WORK/delta.pvrcbn" --shot "$SHOT" \
  -o "$WORK/delta.json" -- "$BIN/triangle" -b -bw 0 -bfs 1 -w 160 -h 90
"$MTK" play "$WORK/delta.pvrcbn" -o "$WORK/delta.rgba"
```

## SNL 與其他場景

SNL 測試須自備相容的原始碼壓縮檔。請將 `SNL_SHA256` 設成從可信來源取得的 SHA-256。需要 Vulkan 開發工具、glslang、SPIR-V 工具和場景腳本列出的依賴。第一次建置會下載素材並驗證。只在支援的同一個鏡頭內變動時間。

```bash
bash tests/record_snl.sh /path/to/SNL-Aster-Basin-V1-V5-Source.zip "$PVR" "$WORK/aster"
(
  source "$WORK/aster/.venv/bin/activate"
  python3 tests/regression_snl.py "$WORK/aster" "$PVR" "$WORK/aster-cross"
)
```

InVitro2、Solar Bay V4 和 Helios V6 的歷史結果使用特定版場景。公開版未包含這些場景的原始碼、素材和專用修改腳本。
