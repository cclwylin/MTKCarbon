# MTKCarbon 交接紀錄

**dEQP 雙向回歸**　台灣時間 2026-12-22 09:11:45（2026-12-22T01:11:45Z）的[檢查點](reports/deqp-resumed.json)。核對程序時有 3/4 個工作在執行。

## 全量進度

| API | 原生已處理 / 符合條件 | 原生 Pass | 原生 Fail | 原生驅動崩潰 | 交叉已查 | 雙向相同 | 僅單向 | 僅 MTK 自播相同 | 無可比讀回 | DriverTiming | Pass 待驗 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Vulkan | 1,638,673 / 3,163,559 | 695,701 | 558 | 2 | 110,686 | 99,017 | 2,572 | 2,902 | 6,195 | 0 | 585,015 |
| GLES | 100,708 / 100,708 | 94,942 | 149 | 0 | 26,176 | 17,615 | 0 | 0 | 8,552 | 9 | 68,766 |
| 合計 | 1,739,381 / 3,264,267 | 790,643 | 707 | 2 | 136,862 | 116,632 | 2,572 | 2,902 | 14,747 | 9 | 653,781 |

相較台灣時間 2026-12-22 08:34:16 的快照，原生已處理 +17,920 例，原生驅動崩潰 +0 例，交叉已查 +1,964 例，雙向相同 +1,301 例，僅 MTK 自播相同 +584 例。

逐圖 SHA-256 已核對 Vulkan 雙向 26,126 張、僅 MTK 自播 12,219 張，GLES 雙向 1,309 張。每張圖只計一次，僅統計留有逐圖雜湊的案例。

Vulkan 有 4 例原廠錄製失敗、10 例原廠播放未實作 `vkGetMemoryFdKHR`。另有 2,558 例原廠播放兩種錄檔都在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作。MTK 播放兩份錄檔均與原生相同，僅列單向。其中 168 例原廠自播與匯出另有重複範本指標的載入錯誤。所有單向案例均保留 `cross_error` 及另一方向的讀回結果。「僅 MTK 自播相同」指原廠未實作該 Vulkan 呼叫或未記錄該類範本資料，MTK 錄製與自播的讀回均符合原生。這些案例計入已查，單獨列計。Vulkan 雙向相同的案例中，2,524 例使用固定裝置位址配置，未驗證原廠播放器在任意位址下的相容性。Vulkan 有 2 例原生驅動崩潰（`DriverCrash`），已保留逐例證據。這些測項未取得完整 QPA 結果，不計入 Pass、Fail、逾時或交叉錄放。原生單次繪製逾 5 秒共 4 例，未列入 Pass 或交叉檢查。GLES 有 9 例 `DriverTiming`，已列入交叉已查，未計入無讀回或雙向成功。其他待查交叉問題共 0 例。

<!-- deqp-report-end -->

### 2026-12-22 台灣時間 09:09 續跑，Vulkan 合批與 GLES 第 408 批

- **Vulkan 合批**　原廠錄檔在 MTK 播放第 500,001 次呼叫時超過上限。首例獨立驗證 4 張圖相同。[調整 dEQP 合批播放上限](https://github.com/cclwylin/MTKCarbon/commit/e8325af16a9474cf14acac92b22fd4e6a97cefee)後，僅合錄 2 至 1,000 例的離屏播放可依實錄例數使用 `max(500000, 1024 × 例數)`，其他模式仍限 500,000 次。保留 `fullvk-cross/bulk-failures/binding_model/00042093-1797899930819801516.json.gz`。
- **逐圖驗證**　相同 1,000 例獨立重測播放 597,287 次呼叫。原生、兩次錄製和兩次播放各 14,049,908 位元組，原始內容與影像複製區域完全一致。正式合批用時 59.72 秒，1,000 例均按原索引寫回。五個階段均載入 Mesa 26.2.2，這批隨機描述元使用 `LVP_POISON_MEMORY=true`。另核對正式結果的整例、3,000 段與 15,793 張圖 SHA-256，含 1,000 張主圖及 14,793 張 1×1 儲存影像。
- **GLES 多重取樣**　[修正負向測試與著色器環境](https://github.com/cclwylin/MTKCarbon/commit/3a10e88b18591bcc4588bbc80f8db34cacd81db9)。`glTexStorage2DMultisample` 的 9 倍取樣超過 RGBA8 的 8 倍上限，0 倍取樣則是無效值。播放器現在核對該格式的驅動上限、錄檔錯誤與實際錯誤。分別重現 `GL_INVALID_OPERATION`、`GL_INVALID_VALUE`，兩例均無讀回，只列 `NoReference`。
- **GLES 紋理擷取**　`texture.gather.basic.2d.rgba8.size_pot.clamp_to_edge_repeat` 在交叉環境因隱藏擴充而只能編譯 GLSL ES 3.10。為 `texture.gather.` 保留原生擴充後，正式重查首例 5 張圖雙向相同。另抽驗 basic、offset、offset_dynamic、offsets 共 11 例，93 張圖與完整讀回均一致。兩次暫停的原始批次及記號均已歸檔，獨立驗證未加到全量統計。
- **測試**　`make test` 6 項 C++ 測試通過，Python 858 項中 850 項通過、8 項略過。保留原檢查點及 Mesa 單次直接繪製超過 5 秒略過的規則。

### 2026-12-22 台灣時間 08:30，逐圖 SHA-256

- 08:30:30 從 Vulkan 交叉 107,641 例、GLES 交叉 25,728 例切換至[逐圖驗證](https://github.com/cclwylin/MTKCarbon/commit/e8348d9beec39c95f9ec73ded31818ec985abb70)，保留舊結果。測試工具針對 Mesa 26.2.2 實際讀回計算每張圖的原始像素 SHA-256，保留順序、整段和整例核對。影像雜湊不包含長度或檔頭，不轉換 PNG。只核對測試讀回，未擷取每次 draw 後未被讀回的附件。
- **Vulkan**　08:32:01 首批 1,000 例耗時 87.28 秒。[8,720 張結果圖](reports/vk-images1000.json.gz) 含 1,000 張 8×8 R32_SINT 主圖及 7,720 張 1×1 儲存影像，包含 CTS 的保留槽。依 `vkCmdCopyImageToBuffer` 的實際區域和偏移分圖，原生、PVR 錄製、MTK 播放、MTK 錄製、PVR 播放共核對 43,600 個 SHA-256，差異 0。另從五份原始讀回重新計算，逐例與檢查點一致，每份 5,977,312 位元組。僅 MTK 自播的案例另比三份。其他 Vulkan 測項尚未辨識影像邊界的資料按讀回區段計算 SHA-256，不計為逐圖驗證。
- **GLES**　[第 403 批](reports/gles-images403.json.gz) 有 61 例雙向、965 張圖，原生、MTK 播放、MTK 錄製、原廠播放的像素雜湊一致。原廠錄製沒有獨立的像素流。另有 3 例狀態查詢無讀回。依格式及矩形核對，每張圖各自計算，混合資料中的緩衝區不計為圖。
- **測試與證據**　`make test` 的 6 項 C++ 測試通過，Python 共 854 項，846 項通過、8 項略過。 保留在 `$WORK/resumed/mesa262/batch1000/` 的獨立 12 例雙向和 3 例僅 MTK 自播測試皆符合原生，未加入全量。排程沿用半小時，新增的逐圖數量見 `verified_outputs`，Vulkan 雙向、僅 MTK、GLES 雙向分開列計。

### 2026-12-22 台灣時間 08:27，Vulkan 每批合錄 1,000 例

- **正式進度**　08:19:42 從交叉已查 102,737 例續跑。[cb054fb](https://github.com/cclwylin/MTKCarbon/commit/cb054fb) 和工作區 `$WORK/continue.sh` 使用 `--batch 1000 --bulk-work /dev/shm --jobs 4 --mtk-only-unimplemented`。半小時排程已同步。08:21:19 首批完成，跨 8 份原生檢查點，1,000 例雙向相同，每個程序各 3,000 段讀回，耗時 92.15 秒。五個程序都載入 Mesa 26.2.2。原有 2,422 份交叉批次中 2,421 份雜湊不變，`00034603` 的舊列全部保留。
- **單例**　同一索引區間另有 520 個 inline uniform 範本候選，四路單例補驗。至 08:24:42，從啟動起 300 秒合計新增 1,520 例，1,093 例雙向相同，427 例確認原廠缺漏且 MTK 錄製、自播均相同，無未解差異。支援的呼叫仍做雙向。首批的 92.15 秒不含單例耗時。
- **差異定位**　[獨立試驗和正式統計](reports/vk-batch1000.json) 分開保存。另一組 1,000 例在未初始化時有 724 例不一致。首例為第 50 筆 `noiub.uab.call.noia.0`，合批時第二段未寫入的位元組不同，單例正常。僅在隨機描述元合批時對原生、兩次錄製和兩次播放設定 `LVP_POISON_MEMORY=true`，由 lavapipe 在配置時初始化記憶體。保留所有原始位元組，重測同一清單後 1,000 例皆一致，每個程序的完整讀回各 4,073,324 位元組。獨立重測未加入全量。
- **檢查與恢復**　[正式首批逐例 SHA-256](reports/vk-batch1000-readbacks.json.gz) 含 1,000 組共 5,000 個雜湊。每例按原順序包含每段的 8 位元組長度與完整資料。能定位時只重查有差異的案例，整批錯誤二分重試，原始索引與問題列留在 `$WORK/fullvk-cross/bulk-failures/`。先寫入確定的結果，單例補齊前索引可能不連續。重啟依目錄和已存索引續跑。切換與測試證據在 `$WORK/resumed/mesa262/batch1000/`。`make test` 通過 6 項 C++ 測試，Python 共 843 項，835 項通過、8 項略過。

### 2026-12-22 台灣時間 08:10，GLES31 紋理層級查詢

- **修正**　08:03:16 第 388 批第 2 筆 `dEQP-GLES31.functional.state_query.texture_level.texture_2d.samples_float` 暫停。MTK 播放原廠錄檔時在 `0xd12c` 拒絕 `glGetTexLevelParameterfv(GL_TEXTURE_2D, …, GL_TEXTURE_SAMPLES, …)`，錄製端也只保留了紋理緩衝區的幾種屬性。[31d308f](https://github.com/cclwylin/MTKCarbon/commit/31d308f3eb78967ea909fe97faebec90167749b1) 補齊浮點與整數的純量查詢，檢查目標、層級和結果長度，播放時比對驅動實際回傳值。
- **核對**　Mesa 26.2.2 的 [12 個獨立案例](reports/gles31-texture-level.json.gz) 共 103 筆查詢，MTK 錄製事件的操作碼、目標、層級、屬性和回傳值位元均與原廠一致。首例的 4 次查詢分別讀取層級 0、0、0、3。原生 Pass 且無影像讀回，MTK 錄製端仍拒絕輸出空影格。正式批次只重試第 2 筆，第 1 筆未變，重試結果為 `NoReference`，未計入雙向成功。獨立測試不併入全量。`make test` 的 6 項 C++ 測試通過，Python 共 835 項，827 項通過、8 項跳過。
- **續跑**　原批次、單例重現及已解除的暫停記號保留在 `$WORK/resumed/mesa262/perf0804/`。08:06:41 從原檢查點接續，第 388 批已完成。GLES 原生已跑完，Vulkan 原生及兩個 API 的交叉工作繼續執行。維持 Mesa 單次直接繪製超過 5 秒的略過規則。
- **Vulkan 效能取樣**　正式四路交叉工作取樣 30.26 秒，新增 21 例。父程序與工作程序合計用掉 1.65 CPU 秒，占這組程序 CPU 時間的 2.16%，其餘 74.81 CPU 秒來自子程序。另測 11 個隨機描述元單例，工作程序占 1.75%，其中 6 例雙向、5 例僅 MTK，與之後的正式結果和原生讀回雜湊相符。兩次取樣均含程序內的原生函式庫，比例不能直接換算成改寫後的加速幅度。維持現有 C++ 與 Python 分工及 `--jobs 4`。

### 2026-12-22 台灣時間 08:01，Vulkan 四路錄放與 GLES31 UBO

- **四路續跑**　[0cd758a](https://github.com/cclwylin/MTKCarbon/commit/0cd758a800042f2d82d5e90d984c977c4ca94634) 將 Vulkan 交叉工作擴充至最多 4 路。工作區的 `$WORK/continue.sh` 和半小時排程都使用 `--batch 48 --jobs 4 --mtk-only-unimplemented`。07:50:47 從 102,083 例接續，07:54:54 從 102,172 例啟用持續補派。連續的獨立單例有空位就補派，最多同時 4 例，執行中和等待寫入合計最多 8 例。只有父程序持鎖，依目錄順序寫入。重試、大型影像複製和空間不足仍退回序列，維持原總磁碟額度。核對切換前 2,420 份 Vulkan 交叉批次，2,419 份雜湊不變，進行中的批次保留所有舊列，新增索引連續符合原生 Pass 清單。
- **合批限制**　07:49:26 依當時的原生 Pass 佇列試排，待驗 542,177 例中的前 13,527 例屬於 `binding_model.descriptorset_random`，必須各自錄製以免記憶體殘值改變讀回。這些案例可以並行。一般錄製每批上限 48 例，不跨原生檢查點（每批最多 256 例）。`vk_groups.py run` 的 1,000 例預設值不適用於全量交叉工作。
- **實測**　[每段 110 秒的記錄](reports/vk-jobs4.json)中，兩路完成 29 例，四路等整組完成時查了 36 例，四路持續補派時查了 59 例。三段均為不同的隨機描述元單例，著色器和僅 MTK 自播的比例不同，無法據此推定固定加速倍數。相較 07:40:08，全量 Vulkan 原生 Pass 增加 16,384 例，交叉增加 376 例，待驗仍淨增 16,008 例。新增 307 例雙向相同，921 段讀回符合原生。另 69 例實際解碼原廠遺漏的 inline uniform 範本資料，MTK 單例錄製和自播的 207 段讀回符合原生。
- **GLES 修復**　07:56:49，第 386 批第 20 筆 `dEQP-GLES31.functional.ubo.random.all_per_block_buffers.13` 暫停。原廠錄檔在 `0x1310c` 的連結資料中有 204 個 uniform，`BlockD` 含 168 個欄位。MTK 錄製及播放都拒絕超過 128 欄的區塊。[241fc76](https://github.com/cclwylin/MTKCarbon/commit/241fc76d7832e5846ae319905d54390a42db11fe) 將 UBO 欄位上限與 uniform 宣告上限統一為 256，錄製時核對驅動實際回傳的索引數量，SSBO 維持 128。只重試該筆，前 19 筆未變，原生 SHA-256 仍為 `154b05a291a74044a49531fe1a76e5c99cfa0bc5b978545c6be5013ebd80db81`。08:00:05 續跑。第 13 到 24 例中有原生 Pass 的 [11 例](reports/gles31-ubo-random.json.gz) 均為 `Both`，共 506,880 位元組逐一符合原生。
- **獨立重測與測試**　抽測相鄰案例時誤含尾碼 `.20`，此例先前單次直接繪製 5,000,293,710 ns，保留 `SlowTimeout`，未進入交叉批次或增量。獨立測試時原廠播放觸及 1,536 MiB 位址空間限制，暫調至 2,048 MiB 可完成，該調整未保留。工作區 `resumed/mesa262/jobs4` 保存切換資料與 UBO 原始批次。正式版 `make test` 通過 6 項 C++ 測試，Python 832 項中 824 項通過、8 項略過。新增錄放均使用 Mesa 26.2.2。

### 2026-12-22 台灣時間 07:40，GLES2 紋理複製與零尺寸影像

- **從畫面複製紋理**　07:12:14，第 370 批第 35 筆 `dEQP-GLES2.functional.texture.specification.basic_copyteximage2d.2d_alpha` 暫停。MTK 錄製時的畫面與原生相同，但錄檔漏了複製指令，原廠播放結果不同。反向播放時，MTK 只接受預期有錯誤的複製呼叫，在偏移 `0xc808c` 拒絕原廠的正常指令。[122533a](https://github.com/cclwylin/MTKCarbon/commit/122533a93c7d6ba80bc56e2f4675a755b4cd2524) 補上 `glCopyTexImage2D` 和 `glCopyTexSubImage2D` 的錄製及播放。播放時從目前讀取的 framebuffer 複製，保留來源矩形、目的偏移與 mip 尺寸，負向測試仍核對實際錯誤。
- **複製驗證**　[20 個單例](reports/gles2-texture-copies.json.gz) 涵蓋五種格式、2D 和立方體紋理、整張與局部複製。兩種錄檔的 500 筆複製呼叫順序與參數相同。依原生矩形從原廠播放的 160×90 畫面取回像素後，原生、MTK 錄製及兩向播放的 350 次讀回共 1,745,920 位元組逐一相同。首例 5 次讀回的 SHA-256 仍為 `d0def45e0a2ecea776b86081b524cd67bda757582689260f62c4595ca411ed1f`。只重試第 35 筆，前 34 筆未變，07:36:09 續跑。
- **零尺寸紋理**　07:36:36，同批第 58 筆 `dEQP-GLES2.functional.texture.completeness.2d.not_positive_level_0` 暫停。原廠錄製交給 MTK 播放符合原生，MTK 錄製器卻拒絕非空指標的 0×0 `glTexImage2D`。立方體紋理也可重現。[e08facd](https://github.com/cclwylin/MTKCarbon/commit/e08facde7a3ab4cf0b9b50081a7932d6416f93ed) 保留紋理尺寸及零長度資料，不讀取指標或標記已有像素上傳。[兩個單例](reports/gles2-empty-levels.json.gz) 的 7 個空層定義一致，7 次讀回共 114,688 位元組均與修正前後原生相同。只重試第 58 筆，前 57 筆未變，07:39:01 續跑。
- **檢查點與測試**　22 例的正式批次均為 `Both`，逐例核對讀回雜湊和矩形，獨立重測不另計。兩次原始批次、四份摘要和已解決的暫停記號保存在工作區 `resumed/mesa262/check0730`，單例檔案封存於同處的 `diagnostic-artifacts.tar.zst`，已比對原檔。最後一次 `make test` 通過 6 項 C++ 測試，Python 827 項中 819 項通過、8 項略過。另以程序載入路徑確認 Mesa 26.2.2。原生單次直接繪製超過 5 秒才列 `SlowTimeout`。
- **本期增量**　Vulkan 新增 233 例雙向相同，699 次讀回均與原生相同。另 24 例有 MTK 實際解碼 `vkUpdateDescriptorSetWithTemplate` inline uniform 資料的證據，原廠未記錄該資料，MTK 單例錄製及自播的 72 次讀回均符合原生，只列 `mtk_only`。GLES 新增 452 例雙向相同，核對 1,856 次影像讀回及 183 例其他型別讀回（10,124,824 位元組）。另有 256 例無讀回。

### 2026-12-22 台灣時間 07:02，GLES3 索引混色與色彩遮罩查詢

- **原因與修正**　06:52:33，GLES 第 360 批首例 `dEQP-GLES3.functional.state_query.indexed.blend_isenabledi` 暫停。交叉環境隱藏了 `GL_EXT_draw_buffers_indexed`，原生觀測與兩個錄製程序均回報 `NotSupported`。[e58ae52](https://github.com/cclwylin/MTKCarbon/commit/e58ae5267bee3dcc753ee1a578822914b913c6a3) 讓受影響的 9 例保留 Mesa 原生擴充，其餘 GLES3 索引查詢維持原設定。
- **獨立驗證**　[9 例單例紀錄](reports/gles3-indexed-state.json.gz) 中，原生、原廠錄製與 MTK 錄製的 dEQP QPA 都為 Pass。用 MTK 播放原廠錄檔，896 次查詢、1,088 個分量逐一與三份 QPA 相同。這些測項只查詢狀態，無影像或緩衝區讀回。MTK 錄製命令要求一幀，得到零幀後結束，無 MTK 錄檔可供原廠播放。正式批次 9 例均列 `NoReadback`，未計入雙向成功，獨立重測不另計。
- **續跑**　原批次、暫停記號與重現資料保存在 `$WORK/resumed/mesa262/check0701/`。只重驗原批首例，07:01:39 從檢查點續跑，三個工作均載入 Mesa 26.2.2。`make test` 六項 C++ 測試通過，Python 811 項通過、8 項跳過。至 07:02:31，Vulkan 新增 294 例雙向一致，共 882 筆讀回。另 53 例均確認原廠遺漏 inline uniform 範本資料且 MTK 實際解碼，錄製與單例自播共 159 筆讀回符合原生，僅列 `mtk_only`。

### 2026-12-22 台灣時間 06:37，Vulkan 時間戳查詢的兩例原生驅動崩潰

- **重現**　06:11:33，原生批次 `pipeline/00587520` 在索引 587718 收到 SIGSEGV。`dEQP-VK.pipeline.monolithic.timestamp.misc_tests.reset_query_before_copy_large_stride_0` 與相鄰的 `_1` 分開執行時，開啟及關閉 Gallium 追蹤均會崩潰，過程未載入錄放層。兩份 dEQP 診斷均以 `#terminateTestCaseResult Crash` 結束，堆疊指向相同的 lavapipe 呼叫位置。
- **原因與限制**　[CTS 測例](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/pipeline/vktPipelineTimestampTests.cpp#L2971-L3050) 重置查詢後僅複製一筆結果，配置 16 bytes 的緩衝區，指定 64 MiB 的跨距。追蹤顯示 [Mesa 26.2.2 的 lavapipe](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-26.2.2/src/gallium/frontends/lavapipe/lvp_execute.c#L3443-3459) 在查詢不可用時按跨距處理緩衝區。驅動本身仍會崩潰，未修改 Mesa、測項參數或 5 秒規則。
- **檢查點**　[5e7b1a5](https://github.com/cclwylin/MTKCarbon/commit/5e7b1a5f806f0299acae70469462cf72dabda682) 僅對上述兩個名稱開啟 dEQP 崩潰診斷並單例執行。核對驅動雜湊、堆疊、訊號與終止標記後單列 `DriverCrash`，無完整 QPA 結果，不計入 Pass、Fail、SlowTimeout 或交叉驗證。未符合條件的中斷仍須暫停。原批次與暫停記號保存在 `$WORK/resumed/mesa262/fix04/`，正式 QPA 保存在 `$WORK/fullvk/crashes/`，續跑時須保留。
- **驗證與續跑**　原批次前 193 例及 Pass 清單未變。06:36:37 恢復後，索引 587719 也取得同一崩潰證據，587720 正常通過。獨立重測未加入全量統計。`make test` 六項 C++ 測試通過，Python 810 項通過、8 項跳過。相較 06:08:02，Vulkan 新增 105 例交叉，315 筆讀回全部雙向一致。GLES 新增 272 例，68 例雙向一致、204 例無讀回。

### 2026-12-22 台灣時間 06:08，GLES 紋理緩衝區讀回修復

- **重現與修正**　GLES 第 339 批第 12 例 `dEQP-GLES31.functional.image_load_store.buffer.store.rgba32f` 於 06:01 暫停。MTK 播放器把 `GL_TEXTURE_BUFFER` 的唯讀映射當成上傳而拒絕，獨立觀測器也漏了這類讀回。[533f7f9](https://github.com/cclwylin/MTKCarbon/commit/533f7f9e670845ddf011e688ee6d22910ff54ca4) 讓播放器直接讀取重播時的緩衝區，並檢查映射範圍與解除映射結果。觀測器同步記錄實際存取旗標、偏移與長度。
- **驗證**　保留原批次與暫停記號。正式重驗僅更新失敗的第 12 例，前 11 例維持原樣。原生、獨立觀測、MTK 錄製與兩向播放的 1,024 bytes 完全相同，SHA-256 為 `fbb82b098ba710f71d811c9a57bb009a72ed077c6aee8b3a86c9deebbb6cdf0e`。六個獨立單例均通過，未另計入全量。`make test` 的六項 C++ 測試通過，Python 共 814 項，806 通過、8 跳過。
- **續跑**　06:06:51 從既有檢查點恢復，已核對執行中程序載入 Mesa 26.2.2。至 06:08:02，正式批次有 30 例紋理緩衝區讀回雙向一致，共 16,896 bytes。Vulkan 新增 22 例已確認原廠遺漏 `vkUpdateDescriptorSetWithTemplate` 的 inline uniform 資料，MTK 實際解碼後的錄製與單例自播共 66 筆讀回均符合原生，僅列 `mtk_only`。

### 2026-12-22 台灣時間 05:53，dEQP 改用 Mesa 26.2.2

- **切換分界**　05:42:46 起，Vulkan 和 GLES 的新測試使用 Mesa 26.2.2-2、LLVM 21.1.8。已從錄製和播放程序核對實際函式庫。先前 Mesa 25.0.7 已查的 Vulkan 原生 1,451,086 例、交叉 100,925 例及 GLES 原生 100,708 例、交叉 20,964 例均保留。未重跑已完成的部分。新版的交叉測試另外取得同版原生讀回供比對。
- **續跑**　[切換紀錄](reports/deqp-mesa-transition.json) 保存分界、批次數和雜湊。從 `/workspace/mtk-env.sh` 載入新版驅動與 Vulkan-Headers 1.4.355。用相同 dEQP 程式和清單重建 Vulkan 索引，只變更驅動及對應的索引雜湊。核對 `$WORK/resumed/mesa262/old` 的 12,679 個批次，原紀錄全部相同。Vulkan 交叉 `binding_model/00032811` 和 GLES 交叉第 328 批接續追加。GLES 原生已完成，其餘三個工作持鎖執行。保留 `--jobs 2 --mtk-only-unimplemented` 和單次直接繪製逾 5 秒略過規則。
- **Vulkan**　[226f161](https://github.com/cclwylin/MTKCarbon/commit/226f161) 修復 `vkCreateDevice` 遇到 `1000148000` 及後續功能鏈時的錄放錯誤。一般錄製保留完整功能欄位。原廠 2026 R2 無法解碼其中五種結構，交叉測試使用[原廠相容格式](docs/TESTING.md#全量-deqp-執行)。保留的原廠錄檔、完整 MTK 自播、原生及兩向錄放的 3 段讀回共 716 bytes 逐位元組一致。已保留原始批次和單例於 `$WORK/resumed/mesa262/fix01`。
- **GLES**　[d3aae48](https://github.com/cclwylin/MTKCarbon/commit/d3aae48) 修復第 329 批 `shared_colorbuffer_clear.rbo_rgba32f`。先前只有 `glClearBuffer*` 能在沒有繪製的情況下啟用浮點讀回，現亦接受含顏色位元的合法 `glClear`。128 × 128 RGBA32F 的 262,144 bytes 在原生、錄製與兩向重播完全相同。檔案保留在 `$WORK/resumed/mesa262/fix02`。兩個待修案例各只替換原批失敗列，獨立重測均不加入全量。
- **新版增量**　截至 05:53:53，Vulkan 新增原生 12,032 例，交叉 94 例全數雙向一致。GLES 新增交叉 219 例，175 例雙向一致、44 例無讀回。切換後沒有新增單向、僅 MTK、計時或慢速略過案例。`make test` 的 6 項原生測試通過，809 項 Python 測試通過 801 項、略過 8 項。

### 2026-12-22 台灣時間 05:29，恢復 dEQP 雙向回歸

- **GLES 第 317 批**　[216dd05](https://github.com/cclwylin/MTKCarbon/commit/216dd05) 保留負向 compute 測試需要的 GLSL ES 3.20 擴充，避免 Mesa 結束碼 -11。播放時先確認程式、間接緩衝區與工作群組上限，再核對預期的 GL 錯誤。45 個單例重錄與 45 份保留錄檔重播均無拒絕，全部沒有可比讀回。
- **續跑後的緩衝區測試**　[a93d6d1](https://github.com/cclwylin/MTKCarbon/commit/a93d6d1) 補回原廠在錯誤的 `glBufferData` 前查詢映射狀態所產生的訊息，並在 `glCopyBufferSubData` 解除映射前核對除錯佇列、訊息長度與內容。獨立驗證 41 例，1 例兩次讀回均與原生一致，40 例無讀回。映射控制的 8 bytes 亦一致。原批只重查暫停列，其餘列不變。兩次原批與記號保留於 `$WORK/resumed/check54` 和 `check55`。獨立測試不加入全量。
- **續跑狀態**　6 項原生測試通過，803 項 Python 測試通過 795 項、略過 8 項。05:28:31 從原檢查點恢復，GLES 原生已完成，其餘三個工作持鎖執行。沿用 dEQP 的 Mesa 25.0.7 與單次直接繪製 5 秒門檻。Vulkan 交叉維持 `--jobs 2 --mtk-only-unimplemented`，已恢復每半小時回報。

### 2026-12-22 台灣時間 05:21，C++ 匯出驗證完成，準備恢復 dEQP

- 已依要求完成 Google Drive 的 35 份專案。21 份單一 ZIP 與 14 組分卷，共 61 個檔案，逐一核對雜湊。目錄另有 README.txt、SHA256SUMS 和逐幀 CSV。GitHub 只保留程式、說明及驗證摘要。
- [Sascha 90 新版結果](reports/sascha90-cpp-mesa262.csv) 使用 Mesa 26.2.2 重建 90 份原生讀回，78 份沿用 MTK 錄檔，12 份以相同驅動重錄。MSAA 上限由 4× 變成 8×，加速結構所需暫存空間與 shader 二進位格式有變，文字疊圖也呈現不同的 LLVM 版本。新版每案連跑兩次，180 份完整讀回共 18,641,408 bytes 與 180 張 PNG 解碼後差異均為 0。
- `timelinesemaphore` 第二輪原先會繼續更新粒子。僅在明確辨識零起始時間軸與完整暫存上傳時，重建計數器並重播該次上傳，保留原有目的緩衝區及描述集。還原重用的暫存 handle 後，清理階段可正確釋放持續使用的資源。獨立連跑三次均與原生一致，14 項匯出測試通過。
- 使用者已要求接續 dEQP。從保留的第 317 批開始，先重測並處理待修案例。既有全量的驅動與新的 benchmark 驗證分開，兩者不混計。

### 2026-12-22 台灣時間 05:13，Benchmark 單幀 C++ 與 PNG

- dEQP 全量回歸和排程維持暫停。原暫停記號與第 317 批資料仍在，未更新全量數字。
- 用 MTKCarbon 與 Mesa 26.2.2（llvmpipe / lavapipe，LLVM 21.1.8）驗證 Aztec Normal、Aztec High、Manhattan 3.0、Manhattan 3.1、In Vitro、SNL Aster Basin 及 Solar Bay Helios。每份 60 幀來源取 0、10、20、30、40。35 個專案全部通過，每個專案一次初始化、兩次 ROI。70 次完整讀回共 1,225,728,000 bytes，80 張 PNG 解碼後共 182,016,000 個 RGBA 像素，差異均為 0。見[逐幀雜湊](reports/benchmark-cpp.csv)。
- 執行 `./MTKCarbon cpp INPUT.pvrcbn --frame 10 -o sample-frame10 --verify --repeat 2`。專案的 `main.cpp` 呼叫 `init.cpp` 的 `init()`，重複執行 `roi.cpp` 的 `roi()` 後釋放資源。`make run REPEAT=3` 使用 zlib 直接輸出編號 PNG 與連續原始讀回。見[使用方式](docs/CPP.md)。
- Aztec High 第 10 幀修正陰影立方體貼圖只更新部分面時遺失其他面的問題，原先 859 個像素差異歸零。Aztec Normal 第 30 幀補回每輪必須還原的 GPU 資料。單幀 headless Vulkan 重用實際取得的影像，處理重複執行所需的 fence 與二元 semaphore 狀態。Manhattan 3.0 保留非有限浮點數的原始位元。In Vitro 修正裁切後 shader group handle 與 SBT 的對應。
- Helios 的來源驗證保留 TLAS 更新和所有等待，在已核對的著色器組合下省略未取樣的 36 次獨立光追。另以完整指令核對第 0 幀。兩層 PNG 為 8 位元預覽，完整 RGBA32F 另逐位元組比對。Aster 目前拒絕含巢狀上傳的其他幀，例如第 50 幀。
- Google Drive 的 `MTK/Benchmarks/CPP` 使用 `benchmark-frameN.zip` 或依序串接的 `.zip.001` 等分卷。只發布驗證通過的專案，原始錄檔與專案資產不進 Git。另行重測的 Sascha 90 與本批分開統計，`timelinesemaphore` 第二輪結果仍待確認。

### 2026-12-22 台灣時間 04:23，單幀 C++17 匯出與 Sascha 90

- **現況**　dEQP 的四個工作和半小時排程維持暫停，GLES 第 317 批待修記號與原始資料仍在。這次只將 MTKCarbon 錄檔列入 Sascha 驗證，沒有更動 dEQP 統計。
- **使用**　執行 `./MTKCarbon export-cpp INPUT.pvrcbn -o frame-cpp --verify`。修改 `frame-cpp/main.cpp` 後用 `make -C frame-cpp run` 重新編譯並執行。可用 `make -C frame-cpp preview` 產生 PNG，需 ImageMagick。多幀可用 `--frame N` 依既有裁切流程取單幀。見[匯出說明](docs/CPP.md)。
- **實作**　完整 Vulkan 用播放器解碼的實際邊界產生依序呼叫的 C++。常用繪製、派送、viewport、push constants 可直接修改。複雜參數與上傳資料另存，保留 `commands.cpp`、資源和讀回 layer 即可獨立建置。GLES 限單一 EGL pbuffer 與一次 RGBA8 讀回。六份精簡範例均可產生獨立專案。
- **修正**　新版 MTK `renderheadless` 使用完整命令串與線性影像。初版匯出器錯走精簡格式，在開頭的 instance manifest 失敗。現在與播放器共用格式判斷，驗證零次 present、139 筆命令、3 次繪製、完整 1024 × 1024 RGBA8 讀回。其餘完整 Vulkan 仍要求一次 present。
- **驗證**　兩次全新目錄執行 `tests/sascha_cpp.py` 均為 90/90，兩份 CSV 相同。每例重新編譯 `main.cpp` 並連結，內容相同的共用 C++ 與讀回 layer 重用編譯結果。核對 MTK 播放和保存的原生畫面，每輪共 9,320,704 位元組，差異 0，含 Alpha。89 例為 160 × 90，另 1 例為 1024 × 1024。`computecullandlod` 使用既有 UBO 同步修正版。見[逐例報告](reports/sascha90-cpp.csv)。
- **測試**　開啟 `MTK_CPP_TEST=1` 並指定 MTK 的 triangle 和 renderheadless 錄檔後，`make test` 的 767 項 Python 測試與 6 項原生測試均通過。解壓獨立 triangle 專案後重建與原生一致，把 `vkCmdDrawIndexed` 的索引數從 3 改成 0 再建置，只剩預期背景色。GLES 也驗證了修改 GLSL 及裁切後的單幀。

### 2026-12-22 台灣時間 04:03，依使用者指示暫停 dEQP

- **暫停狀態**　四個程序都已退出，沒有持鎖者。GLES 原生已完成，半小時排程已暫停。保留 `repair-request.json`、全量檢查點與 `$WORK/resumed/check54/original`。等使用者要求恢復後再處理待修案例及續跑，暫停期間改做單幀 trace 匯出可編輯 C++ 專案。
- **待修案例**　03:35:46 在 GLES 第 317 批第 3 筆 `dEQP-GLES31.functional.debug.negative_coverage.callbacks.compute.program_not_active` 暫停。全量觀測和原廠錄製均以 -11 退出。獨立重現時，交叉環境隱藏 Mesa 擴充後 GLSL ES 3.20 編譯失敗。移除覆寫後 45 例原生觀測與原廠錄製均通過，但三種模式各有 4 例仍被 MTK 播放器拒絕，涉及未啟用計算程式、無效程式查詢、間接派送和工作群組上限。尚未修正，需核對預期 GL 錯誤、實際程式與緩衝區狀態，保留正常派送的安全檢查。獨立重現結果存於 `$WORK/resumed/check54`，未列入全量。
- **增量**　相較 03:34:42，Vulkan 原生新增 2,048 例均通過，交叉新增 81 例雙向相同，共 243 段讀回。GLES 交叉新增 78 例，其中 13 例雙向相同、65 例無可比讀回，包含上述待修案例。

### 2026-12-22 台灣時間 03:34，GLES 3.1 貼圖狀態查詢

- **暫停與修正**　03:13:55 在第 314 批第 62 筆 `dEQP-GLES31.functional.state_query.texture.texture_3d.depth_stencil_mode_integer` 暫停。原廠錄檔偏移 `0xf518` 的 `glGetTexParameteriv` 查詢 3D 貼圖，MTK 播放器的一般查詢只接受 2D 與立方體貼圖。[修正](https://github.com/cclwylin/MTKCarbon/commit/9b1001cbbeb93a14b5a9b979e8ef4dc1cfcdba61)加入 3D、陣列與多重採樣目標，依目標檢查合法參數，補上 R 軸環繞、通道映射、比較、細節層級及不可變儲存狀態。四種查詢 API 都依原型別逐位元組比對 Mesa 回傳值。
- **獨立驗證**　[同組 256 例](reports/gles31-texture-queries.json.gz)修正前有 185 例拒絕目標、20 例拒絕參數，另 51 例正常。修正後兩組原廠錄檔每組 3,013 次參數查詢及 8 次 `glIsTexture` 均與 Mesa 相同。原生和兩套錄製的 dEQP 紀錄一致，首例依序回傳 6402、6401、6402、6401、6402。這些查詢沒有影像或資料讀回。另驗證 14 個繪製案例，共 108 張影像、1,510,736 位元組。10 例從原廠整張輸出取回原生要求的完整區域，所有案例的原生、MTK 錄製與兩向播放讀回一致。獨立測試均未加入全量統計。`make test` 通過 6 個 C++ 測試程式與 748 個 Python 測試。
- **續跑**　只重試第 62 筆，前 61 筆不變。首例已無拒絕查詢錯誤，保留 `NoReference`。原批次、重測、暫停記號與獨立錄檔保存在 `$WORK/resumed/check53`。03:34:04 續跑，Vulkan 交叉維持 `--jobs 2 --mtk-only-unimplemented`，由同一父程序持鎖寫入檢查點。Mesa 單次直接繪製超過 5 秒的規則未變。
- **增量**　相較 03:08:51，Vulkan 原生新增 14,080 例，5,726 例通過、8,354 例不支援，未新增失敗。交叉新增 445 例，其中 383 例雙向相同，共 1,149 段讀回。另 62 例為原廠遺漏的 `vkUpdateDescriptorSetWithTemplate` inline uniform 資料，逐例確認 MTK 實際解碼，單例錄製與自播共 186 段讀回符合原生，僅列 `mtk_only`。Vulkan 待驗增加 5,281 例。GLES 交叉新增 265 例，208 例雙向相同（64 張影像，另有 144 例共 60,849,232 位元組資料讀回），57 例無讀回。

### 2026-12-22 台灣時間 03:08，GLES3 切換 VAO 後查詢索引緩衝區

- **暫停與修正**　02:49:45 在第 310 批第 31 筆 `dEQP-GLES3.functional.state_query.integers.element_array_buffer_binding_getinteger64` 暫停。刪除緩衝區時，使用中的 VAO 會解除綁定，其他 VAO 仍可持有舊物件。播放器移除名稱映射後，切回另一個 VAO 時在原廠錄檔偏移 `0xbb38` 回報 `unknown 64-bit binding`。[修正](https://github.com/cclwylin/MTKCarbon/commit/02b3cafa50bbb14e83c8b2f324d7be58bd948ce3)保留各 VAO 持有的播放端物件名稱，直到重新綁定或刪除該 VAO。查詢時仍核對錄檔名稱及 Mesa 實際回傳值。
- **獨立驗證**　[14 個查詢與 13 個繪製案例](reports/gles3-element-array-binding.json.gz)均未加入全量統計。14 例的 68 次查詢已核對原生與兩套錄製時的 QPA，並用修正後的播放器驗證修正前後兩組原廠錄檔。問題案例最後兩次查詢依序為 0 和 2。13 例共 46 張影像、2,649,600 位元組，原生、MTK 錄製及兩向播放逐位元組一致。`make test` 通過 6 個 C++ 測試程式及 746 個 Python 測試。
- **續跑**　只重試第 31 筆，前 30 筆未變。該例無影像或資料讀回，保留 `NoReference`。原批次、重測、暫停記號及獨立錄檔保存在 `$WORK/resumed/check52`。03:07:33 續跑，GLES 原生已完成。Vulkan 交叉維持 `--jobs 2 --mtk-only-unimplemented`，由同一父程序持鎖及寫入檢查點。Mesa 單次直接繪製超過 5 秒仍列 `SlowTimeout`。
- **增量**　相較 02:36:09，Vulkan 原生新增 138,496 例，39,953 例通過、98,543 例不支援，未新增失敗。交叉新增 1,117 例，其中 785 例雙向相同，共 2,355 段讀回。另 332 例原廠遺漏 `vkUpdateDescriptorSetWithTemplate` 的 inline uniform 資料，逐筆確認 MTK 實際解碼，單例錄製及自播共 996 段讀回符合原生，僅列 `mtk_only`。Vulkan 待驗增加 38,836 例。GLES 交叉新增 977 例，其中 657 例雙向相同（2,562 張影像，另有 48 例共 94,000 位元組資料讀回），320 例無讀回。

### 2026-12-22 台灣時間 02:36，GLES2 半浮點紋理上傳

- **暫停與重現**　02:21:16 在第 295 批第 51 筆 `dEQP-GLES2.functional.texture.specification.basic_teximage2d.rgba16f_cube` 暫停。原生和原廠錄製通過。MTK 播放器在原廠錄檔偏移 0xc4ef4 拒絕 `glTexImage2D`，MTK 錄製器也無法計算上傳長度。兩邊只認得核心版 `GL_HALF_FLOAT`，遺漏 GLES2 的 `GL_HALF_FLOAT_OES`（0x8D61）。
- **修正與驗證**　[錄製與播放修正](https://github.com/cclwylin/MTKCarbon/commit/528501539e31a1796491d5d0b60dc5400bc79a87)保留原始型別，依 A、L、LA、RGB、RGBA 通道數及每分量 2 位元組計算資料長度與列對齊。[20 個獨立案例](reports/gles2-half-float-uploads.json.gz)修正前均重現，修正後核對 1,060 次上傳及 440 張影像。原生讀回共 1,527,040 位元組，與 MTK 錄製及雙向播放逐位元組相同。原廠播放器輸出的整張畫面另與 MTK 自播全畫面比對，再核對每張原生讀回的完整區域。6 項 C++ 和 744 項 Python 測試通過。獨立重測不併入全量。
- **續跑**　只重試失敗的第 51 筆，前 50 筆未變，30 張影像共 130,944 位元組與原始原生雜湊一致。原批次、重試結果與暫停記號存於 `$WORK/resumed/check51`，獨立錄檔經核對後存於該處的 `probes.tar.zst`。02:35:22 續跑。Vulkan 交叉維持 `--jobs 2 --mtk-only-unimplemented`，由同一父程序持鎖寫入檢查點。單次直接繪製超過 5 秒的規則未變。
- **增量**　相較 02:11:24，Vulkan 原生新增 46,848 例，其中 19,879 例通過、26,969 例不支援，未新增失敗。交叉新增 437 例，341 例雙向相同，共 1,023 段讀回。另 96 例為原廠遺漏的 `vkUpdateDescriptorSetWithTemplate` inline uniform 資料，逐筆確認 MTK 實際解碼，單例錄製與自播共 288 段讀回符合原生，僅列 `mtk_only`。GLES 交叉新增 341 例，213 例雙向相同，含 1,551 張影像及 22 例共 10,546,960 位元組的型別化讀回，其餘 128 例無讀回。

### 2026-12-22 台灣時間 02:11，GLES 3.1 索引狀態與紋理查詢

- **暫停與續跑**　01:54:36 在 GLES 第 289 批第 37 筆 `dEQP-GLES31.functional.state_query.indexed.sample_mask_value_getbooleani_v` 暫停。單例重現時，原生與原廠錄製通過，MTK 播放器在偏移 0xcf44 拒絕有效的 `glGetBooleani_v`。02:09:53 只重試該筆，確認前 36 筆與原批次相同，02:10:05 歸檔暫停記號並續跑。原始批次、重試結果及獨立錄檔存於 `$WORK/resumed/check50`，其中 `independent50.tar.zst` 已比對原檔。為保留 Vulkan 並行空間，另將 `vk-resolve-layout` 和 `vk-use-after-msaa` 下十份舊單例讀回經逐位元組核對後以 `.raw.zst` 保存，原始雜湊見 `check50/archived-probes.sha256`。
- **索引狀態**　[修正查詢型別、索引上限與物件編號轉換](https://github.com/cclwylin/MTKCarbon/commit/60b642588b6e10e4d606befc3f82af0924c0f465)。原廠的 `GL_COLOR_WRITEMASK` 封包只記錄紅色通道，播放時比對該值，再依 GL 預設值、全域及逐緩衝區設定驗證四個通道。三個混色案例保留 Mesa 的 EXT 與 OES draw_buffers_indexed 擴充，避免隱藏任一擴充時的 `GL_INVALID_ENUM`。[49 個單例](reports/gles31-indexed-state.json.gz)共 4,944 次查詢、5,040 個分量均相符。
- **紋理狀態**　續跑前另重現並[修正紋理查詢](https://github.com/cclwylin/MTKCarbon/commit/ee5b5bbfa6f0e065d44997ad41650435fbb10e3f)，核對深度與模板模式、sRGB 解碼、邊框取樣與 RGBA 邊框色。[15 個單例及 4 個影像對照](reports/gles31-texture-state.json.gz)中，15 例的新舊原廠錄檔各 54 次查詢、78 個分量逐位元組相符。4 個對照的 7 張影像共 102,400 位元組，原生、MTK 錄製與兩向播放讀回一致。獨立驗證均不併入全量。全量已依序通過上述 64 個查詢案例，皆無影像或緩衝區讀回，僅列 `NoReference`。6 項 C++ 與 731 項 Python 測試通過。
- **交叉增量**　相較 01:38:56，GLES 已查 +995，雙向 +739，含 2,563 張影像與 248 例共 51,482,512 位元組的型別化讀回，無讀回 +256。Vulkan 已查 +1,337，雙向 +1,136，共 3,408 段讀回。另有 201 例原廠遺漏 `vkUpdateDescriptorSetWithTemplate` 的 inline uniform 資料，逐筆確認 MTK 實際解碼，單例錄製與自播共 603 段讀回符合原生，僅列 `mtk_only`。交叉工作使用 `--jobs 2 --mtk-only-unimplemented`，單一父程序持鎖並寫入檢查點。5 秒單次直接繪製門檻未變。
- **Vulkan 原生**　新增 119,296 例，27,751 例通過、91,399 例不支援、[146 例失敗](reports/vk-multisample-native.json.gz)均在不載入兩套錄放工具的 llvmpipe 重現。96 例立方體相容格式僅支援單樣本，48 例多層或多視圖的模板附件渲染錯誤，另 2 例動態與靜態 alpha-to-coverage 的 RGBA 最大差值為 (0, 0, 1, 1)，容許值為零。相鄰 4 個原生對照均通過。原生失敗未進入交叉佇列。
- **快照後修復**　02:12:29 在第 292 批第 9 筆 `callbacks.shader_directive.primitive_bounding_box` 暫停。交叉環境隱藏擴充，致 Mesa 僅支援 GLSL ES 3.10，原應編譯成功的 3.20 程式失敗。停用著色器快取後，另有 6 個 SSBO 案例在同一設定下崩潰。[保留受影響案例的原生擴充，並驗證進階混色、細分曲面繪製及查詢的預期錯誤](https://github.com/cclwylin/MTKCarbon/commit/32d7a58c476bbcea8f03ce5465d3b7eae81d6135)。[獨立測試 87 例](reports/gles31-negative-shader-state.json.gz)的原生、原廠錄製與 MTK 錄製共 261 份 QPA 均通過，逐例比對編譯與連結狀態相同，皆無讀回。6 項 C++ 與 742 項 Python 測試通過。只重試第 9 筆，前 8 筆不變，原始資料與暫停記號保留在 `check50/directives`。02:17:20 續跑，快照後全量增量留待下次結算。

### 2026-12-22 台灣時間 01:38，GLES3 緩衝區讀寫映射

- **暫停與重現**　01:29:00 在 GLES 第 273 批第 54 筆 `dEQP-GLES3.functional.buffer.map.read_write.map_read.array_full` 暫停。單例重現時，原生通過，MTK 在原廠錄檔偏移 0xc0dc 拒絕同時讀寫的映射。MTK 錄製時沒有為無繪製的兩次讀回初始化輸出，觀測器也未辨識這組範圍。原批、四份摘要、暫停記號及獨立重測資料保存在 `$WORK/resumed/check49`。
- **修正與驗證**　[修正映射的錄製、播放與讀回檢查](https://github.com/cclwylin/MTKCarbon/commit/8b89dfde292610a4dd798583e34651378c46fbb8)。MTK 先驗證映射前的資料與實際 GL 內容，再於解除映射時套用變更並更新索引範圍。核對兩次完整讀回之間的讀寫映射，部分更新從偏移 17 開始改寫 501 位元組，並確認兩端未變。[獨立重測](reports/gles3-read-write-map.json.gz)的 120 例雙向相同，16 例共 32 段各 1,019 位元組讀回，另 104 例共 864 張影像。兩種錄檔的讀寫映射輸入和解除映射時的內容逐筆相同。獨立重測未加到全量。`make test` 通過 725 項 Python 與 6 項 C++ 測試。
- **續跑與增量**　只重試上述第 54 筆，原生雜湊不變，兩向讀回一致，前 53 筆不變。01:37:06 由檢查點恢復。相較 01:23:07，GLES 交叉新增 499 例，360 例雙向相同，含 1,707 張影像及 19 例共 1,761,248 位元組的型別化讀回。其餘 139 例無讀回。全量已執行的 56 個讀寫映射案例與獨立重測相符。
- **Vulkan**　原生新增 73,728 例，逐筆核對篩選後的目錄，編號 160190 至 160192 為既有規則排除的格式能力查詢。交叉新增 566 例，其中 460 例雙向相同，106 例有原廠缺漏的 inline uniform 範本資料，MTK 錄製及自播的 318 段讀回皆與原生相同。原生新增 22,578 例 Pass，待驗淨增 22,012 例。單向及單次直接繪製逾 5 秒的略過數均未增加。

### 2026-12-22 台灣時間 01:23，Vulkan 平行錄放與 MTK 自播驗證

- **並行與速度**　[平行錄放](https://github.com/cclwylin/MTKCarbon/commit/dd1b324c825a2266a630e68a817a0769f2d4bbf5)使用同一個父程序持鎖，兩個子程序各用獨立目錄，結果依序寫回。重試、大型影像複製或空間不足時改為序列。其他工作暫停期間，以[相同的 228 例](reports/vk-parallel-descriptors.json.gz)依序測試 1、2、2、1 個子程序。四次逐例結果和雜湊一致，平均時間由 47.05 秒降至 27.08 秒，這組吞吐量為原來的 1.74 倍。全量每批負載不同，本期原生 Pass 新增 8,351 例，交叉新增 999 例，Vulkan 待驗淨增 7,352 例。
- **新判定**　工作區的 `$WORK/continue.sh` 已使用 `--jobs 2 --mtk-only-unimplemented`。原廠未實作的 Vulkan 呼叫改驗 [MTK 自錄自播](https://github.com/cclwylin/MTKCarbon/commit/19b3569120463700cb26a915420441cdc523d3b5)。逐例確認完整播放紀錄中的呼叫，原生、MTK 錄製和 MTK 自播的完整讀回皆相同才列入 `mtk_only`。本期新增 41 例共 123 段，單獨計入已查。先前 10 例 `vkGetMemoryFdKHR` 獨立重測皆通過，既有單向判定不變。新增的 264 例單向均在新規則啟用前確認原廠未實作 `vkGetDescriptorSetLayoutSizeEXT`，MTK 播放兩種錄檔都符合原生。獨立重測和效能對照均不另計。
- **描述元複製與更新**　00:40:52 首例 `descriptor_combination` 的三段 64 位元組讀回符合原生，原廠播放兩份錄檔均回報未實作。相鄰 `descriptor_copy.compute` 的 256 位元組緩衝區只寫第一個整數，逐例啟動後 99 例完整讀回雙向相同。01:05:59 與 01:12:08 的兩批暫停，首例單跑均通過。逐例定位零步幅的加速結構範本、不可變取樣器與不使用取樣器的影像描述元。MTK 現在依型別取用單元素的實際大小，跳過 Vulkan 要求忽略的取樣器欄位。[原批重測](reports/vk-template-selfplay.json.gz)共 95 例雙向相同，一例無讀回。兩批分別核對 53,664 和 776,600 位元組，含長度欄位。
- **隨機描述元集**　[支援稀疏範本、動態緩衝區與 inline uniform](https://github.com/cclwylin/MTKCarbon/commit/ac03315aae532291dc4ad235a8eab65d2cc0a9e0)。[三個單例](reports/vk-inline-templates.json.gz)的原廠錄檔分別漏存 192、134、39 筆四位元組資料，開關觀測器時原廠自播均以 SIGSEGV 結束。只有解碼到該呼叫的 inline uniform 資料才走 MTK 自播，一般範本照常雙向。01:19:41 的第 27516 例在合批時重用未寫入的記憶體，差異出現在第二段 69,120 位元組的讀回。另取 19 例合批兩次，各有 18 例不同。逐例啟動後 19 例全數雙向相同。原批只重試第 27516 例，保留前六筆及舊結果。
- **續跑**　四次暫停的原始資料與記號存於 `$WORK/resumed/parallel48` 及其 `update`、`next`、`random` 子目錄。最後於 01:21:45 恢復。GLES 原生已完成，交叉新增 644 例，377 例雙向相同，含 956 張影像及 200 例共 32,923,392 位元組的型別化讀回。其餘 267 例無讀回。`make test` 通過 718 項 Python 和 6 項 C++ 測試。Mesa 單次直接繪製逾 5 秒的略過規則不變。

### 2026-12-22 台灣時間 00:32，Vulkan 描述元與 GLES 讀回核對

- **Vulkan**　相較 00:17:36，原生新增 45,056 例，其中 27,948 例通過、17,108 例不支援，未新增失敗。交叉核對 `binding_model` 索引 9015–9668 的 576 例原生 Pass。`push_descriptor` 與 `push_template` 各 16 例雙向讀回相同，197 例無讀回。
- **原廠限制**　新增 347 例單向，含 `mutable_descriptor` 128 例、`push_descriptor` 112 例及 `push_template` 107 例。逐例核對兩種錄製及 MTK 播放兩份錄檔的讀回，均與原生一致。原廠反向播放和單例自播均在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作，其中 53 例另有重複範本指標的載入錯誤。均保留 `cross_error`。
- **GLES**　交叉新增 1,061 例，827 例雙向相同，涵蓋 3,867 張影像及 64 例共 7,864,320 位元組的型別化讀回。其餘 234 例無讀回。四例既有 `SlowTimeout` 均為 Mesa 單次直接繪製逾 5 秒，已確認未進入交叉測試。三個未完成的工作持續執行。

### 2026-12-22 台灣時間 00:17，GLES 3.1 負向狀態查詢與錄放

- **暫停與重現**　12 月 21 日 23:37:22，第 238 批第 11 筆 `dEQP-GLES31.functional.debug.negative_coverage.callbacks.state.enable` 觸發暫停。單例重現時，測試刻意呼叫 `glEnable(0xffffffff)`，原廠錄檔記錄 `GL_INVALID_ENUM`（0x0500），接著由應用程式呼叫 `glGetError`。MTK 在偏移 0xcfec 拒播。原批次、四份摘要與記號保存在 `$WORK/resumed/check46/original`。
- **修正與對照**　[修正錄製與播放](https://github.com/cclwylin/MTKCarbon/commit/6dcc90b03ce045585ddee91ba7a4d71f44dc32dc)後，依呼叫參數、物件狀態、回傳值及緊接的錯誤查詢驗證預期行為，並核對實際 GL 錯誤。失敗的查詢不讀取未寫入的輸出陣列。54 例 `callbacks.state` 中，原有 47 例拒播、6 例無法取得 uniform 位置、1 例只缺讀回。6 例 uniform 在不載入錄製器時，保留 Mesa 原生擴充皆通過，三種遮蔽設定共 18 次均因 SIGSEGV 結束。交叉測試現為該組 uniform 與 active resource 查詢保留原生擴充。
- **驗證範圍**　[獨立重測](reports/gles31-negative-state.json.gz)中，54 例的原生觀測與兩種錄製執行皆通過 dEQP，MTK 可播完原廠錄檔。53 例共 158 組呼叫與錯誤查詢，統一非零指標代號、7 筆 OES 別名及 1 筆經前一個查詢確認的擴充數量邊界（原廠 153、MTK 154）後，封包逐位元組相同。其餘 1 例為原已可播的 framebuffer attachment 查詢。54 例都沒有影像，MTK 無完整影格可供原廠反向播放，全量僅列無讀回。另 6 例繪製對照共 9 張影像，原生、MTK 即時錄製與雙向播放的讀回雜湊全相同，獨立重測未加入全量。
- **恢復與增量**　新增 27 項測試，`make test` 通過 697 項 Python 與 5 項 C++ 測試。`--retry-only` 重試第 11 筆，前 10 筆不變，核對後歸檔記號，00:14:50 恢復。相較 23:35:07，Vulkan 原生新增 4,864 例均通過，交叉新增 106 例，其中 48 例無讀回，58 例經原廠單例自播確認 `vkGetDescriptorSetLayoutSizeEXT` 未實作，僅列單向。GLES 交叉新增 348 例，其中 137 例雙向相同、211 例無讀回。

### 2026-12-21 台灣時間 23:35，Vulkan 空描述元集與綁定切換

- **暫停原因**　23:12:10，`binding_model/00008576` 索引 8785 的 `traditional_buffer.empty_set_layout.set_0_separate_calls` 觸發暫停。索引 8785–8791 共 7 例先前合批執行，缺少逐例原廠自播證據，且讀回格式與既有的四分量向量不同。原批次、四份摘要與暫停記號保存在 `$WORK/resumed/check45/original`。
- **單例驗證**　[修正測試程式](https://github.com/cclwylin/MTKCarbon/commit/44f6c03f6e7a619d3509f75ea88fc11327ee1308)後，這 7 例分開錄放，核對完整讀回長度及每個整數。4 例空集搭配非空集各讀回 4 位元組，值為 1。3 例 `invalidation_rules` 各讀回 64 位元組，依索引順序為 5–20、3–18、5–20。[獨立重測](reports/vk-descriptor-traditional.json.gz)中原生、兩種錄製及 MTK 播放兩份錄檔都逐位元組一致。原廠播放 MTK 錄檔及自播分別在第 39、42 或第 41、44 筆呼叫回報 `vkGetDescriptorSetLayoutSizeEXT` 未實作，均未產生讀回。保留 `cross_error` 且只列單向。索引 8784 的 `only_empty_set` 仍為無讀回。
- **重試與恢復**　新增 4 項測試，舊版未將這 7 例分開執行，修正後 `make test` 通過 670 項 Python 與 5 項 C++ 測試。限定兩個案例前綴，以 `--retry-only` 逐例重試，7 筆與獨立結果一致，批次前 160 筆不變，原始 7 筆仍保存在 `previous`。確認無待修問題後歸檔記號，23:33:53 續跑。獨立測試不計入全量。
- **本次增量**　相較 23:07:55，Vulkan 原生新增 6,144 例均通過，交叉新增 266 例，其中 101 例無讀回，165 例確認原廠播放限制，包含上述 7 例。GLES 交叉新增 235 例，其中 216 例雙向相同、19 例無讀回。

### 2026-12-21 台灣時間 23:07，GLES3 頂點屬性錄製與 Vulkan 取樣覆蓋率

- **GLES3 暫停與修正**　22:49:15，第 230 批第 21 筆 `dEQP-GLES3.functional.draw.random.210` 僅單向通過。`glDrawArrays(GL_POINTS, 7, 5)` 的位置屬性設了 `divisor=1`，普通繪製只需實例 0。MTK 錯把它當成逐頂點屬性，從位移 56 錄了 40 位元組。原廠播放 MTK 錄檔時，白點從 (137, 77) 移到 (79, 44)，MTK 自播則回報 `client array bounds`。[修正錄製器](https://github.com/cclwylin/MTKCarbon/commit/5ffddec0b208919b9db603c439c4807f8b9cf9aa)後，逐實例屬性不套用首頂點或索引範圍。這例改從位移 0 錄 8 位元組，繪製封包與原廠逐位元組一致。
- **驗證與恢復**　單獨修正舊錄檔的屬性範圍也能復原白點。3 次無錄製器的原生執行、MTK 即時錄製、兩向播放和兩種自播的 57,600 位元組完全相同。[152 例隨機繪製與 8 例對照](reports/gles3-client-divisor.json.gz)共 172 張影像符合原生結果，獨立測試不計入全量。新增 5 項測試，舊版失敗 3 項，修正後 `make test` 通過 666 項 Python 及 5 項 C++ 測試。原批次、摘要和暫停記號保存在 `$WORK/resumed/check44/original`。用 `--retry-only` 重試第 21 筆得到 `Both`，核對前 20 筆不變並歸檔記號，23:05:29 續跑。
- **Vulkan 原生**　新增的 [2 例取樣測試失敗](reports/vk-sample-rate-a2c.json)為 `fast_linked_library.multisample.sample_rate_a2c` 的動態及靜態設定。未錄放的原生、單次直接繪製計時和 QPA 影像記錄三種模式均重現，8 例對照均通過。兩例各有 24/192 個樣本與參考不同，都在來源影像的中間欄。保留原生 `Fail`，未送交叉測試。
- **本次增量**　相較 22:38:24，Vulkan 新查 608 例，雙向相同 10 例、無讀回 242 例、單向 356 例。這 356 例均經原廠單例自播確認未實作 `vkGetDescriptorSetLayoutSizeEXT`，其中 37 例另有重複範本指標載入錯誤。GLES 新查 839 例，雙向相同 600 例、無讀回 239 例。

### 2026-12-21 台灣時間 22:38，GLES2 狀態查詢與 Vulkan 原生多重取樣

- **GLES2 暫停與修正**　22:26:51，第 217 批第 25 筆 `dEQP-GLES2.functional.state_query.texture.texture_2d_texture_wrap_s_gettexparameteri` 暫停。MTK 播放器將 `glGetTexParameteriv` 限於不可變性查詢，也缺少浮點查詢的處理。[修正錄製與播放](https://github.com/cclwylin/MTKCarbon/commit/84845bae3c2b9371684463a915ccfa6a8f99e635)後會逐項核對濾波及環繞模式、渲染緩衝區狀態與目前的四分量頂點屬性。允許合法的零寬或零高渲染緩衝區，保留負尺寸及過大配置的檢查。
- **錄放驗證**　[69 例獨立狀態測試](reports/gles2-state-queries.json.gz)中，原廠錄檔原有 22 例遭拒，修正後全部播完。23 例專項測試包含紋理 128 次、渲染緩衝區 87 次、頂點屬性 144 次查詢。對齊非零輸出指標後，359 筆查詢的 MTK 錄製事件、修正前與重新取得的原廠封包一致，並核對原生 QPA 及播放時的驅動回傳值。這些測試沒有完整讀回，無法反向驗證影像，保留 `NoReference`。另選 6 例正常繪製，9 張影像的原生、MTK 即時錄製與兩向播放雜湊均和原批次一致。`make test` 通過 661 項 Python 及 5 項 C++ 測試。
- **恢復**　以 `--retry-only` 重試第 25 筆，核對前 24 筆不變後歸檔暫停記號，22:37:12 續跑。全量已越過連續 57 例 GLES2 狀態查詢，進入 GLES3 緩衝區測試。其餘 12 例精度查詢仍依原順序排隊。GLES 新查 525 例，其中 377 例雙向相同，共 3,059 張影像，另 148 例無讀回。原始批次、單例與重試保留在 `resumed/check43`，獨立重測均未加入全量統計。
- **Vulkan 原生**　`pipeline.fast_linked_library` 新增 144 例 Fail 和 6 例 QualityWarning。[202 例獨立重測](reports/vk-fast-linked-library.json.gz)含 52 例通過對照，關閉錄放後，原生與啟用繪製計時兩次均重現原判定，另有 58 例核對影像日誌。96 例要求 4× 取樣，但 llvmpipe 對 `R8G8B8A8_UNORM` 加上立方體相容旗標後僅回報 1×。另 48 例只有 stencil 第 2 層錯誤，單層對照均通過。6 例警告均為快取未命中。這些失敗與警告不進入交叉測試。
- **Vulkan 交叉**　新增 232 例，其中 18 例雙向相同、80 例無讀回、134 例單向。新增單向均核對原生雜湊和原廠單例自播，原廠播放兩種錄檔皆在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作，其中 19 例另有範本指標重複的載入錯誤。

### 2026-12-21 台灣時間 22:20，GLES31 負向測試的三次暫停

相較 21:36:28，Vulkan 新查 323 例，雙向相同 4 例、無讀回 119 例、單向 200 例。新增單向均逐例核對原生雜湊和原廠單例自播，原廠對兩種錄檔都在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作。原生新增 8 例 Fail 均為前次快照後已[配對重測](reports/vk-mesh-depth-components.json.gz)的網格著色器深度案例。GLES 新查 578 例，其中 327 例雙向相同、251 例無讀回。

三次暫停都發生在 GLES 第 208 批的 `dEQP-GLES31.functional.debug.negative_coverage.callbacks`。每次先保存原批次、摘要和暫停記號，單獨重現並修正，再以 `--retry-only` 重試末筆，逐筆核對前綴不變，歸檔暫停記號後續跑。

- **第 30 筆，21:43:55**　`shader.link_compute_shader` 混合連結計算和頂點著色器。單獨隱藏 `draw_buffers_indexed` 或 `primitive_bounding_box`，以及同時隱藏兩者，三種回報模式下共 9 次都讓 Mesa 在未載入錄製器時崩潰。[保留原生擴充](https://github.com/cclwylin/MTKCarbon/commit/e7696a13c4a4f79cfd458d88d1ee19a989f5d4e0) 後，每種模式的 6 次連結均如預期失敗。共 18 個失敗封包相符，播放時也核對驅動診斷。[9 例單獨錄放與環境對照](reports/gles31-compute-link.json.gz)完成後，22:03:16 續跑。
- **第 37 筆，22:03:21**　`fragment.scissor` 的負寬高會引發 `GL_INVALID_VALUE`，MTK 曾拒絕播放。[修正光柵狀態、查詢與同步物件的錄放](https://github.com/cclwylin/MTKCarbon/commit/c80b54ad774a44dae5a551464c6b58d94d900959)，核對參數、應用程式的 `glGetError` 和實際驅動錯誤。兩個索引混色測試保留原生擴充，以免先回報 `GL_INVALID_OPERATION`。原廠錄製器處理 `glDeleteQueries(-1, ids)` 時崩潰，僅在該錄製步驟將未使用的陣列指標設為空，保留負數。對齊 EXT 別名、輸出指標與同步物件識別值後，[81 例的 237 個封包](reports/gles31-fragment-probes.json.gz)順序與內容一致。22:11:45 續跑。
- **第 64 筆，22:12:05**　`vertex_array.vertex_attribf` 超出屬性索引上限，MTK 曾拒絕預期錯誤。[修正頂點屬性、VAO 和直接繪製](https://github.com/cclwylin/MTKCarbon/commit/567a1fa17c3275d23821db5af29900712906cfed)，拒絕的設定不更新播放狀態。63 個繪製案例中有 45 個在隱藏擴充時崩潰，保留原生擴充後 63 個均通過。12 例的實例數為 −1、索引數為 11，原廠會讀取未使用的索引。僅對這些原廠錄製呼叫提供 11 個零位元組，保留模式、數量和基底頂點。[105 例的 414 個封包](reports/gles31-vertex-probes.json.gz)對齊非零指標後逐位元組相同。22:19:20 續跑，已越過第 209 批的其餘頂點案例。

三個暫停案例及上述負向測試均無完整讀回，保留 `NoReference`，無法驗證反向影像。另選 6 個有讀回的 GLES 2、3、3.1 正常案例，12 張影像的原生、MTK 即時錄製及兩向播放雜湊均與原批次一致。獨立重測均未加入全量統計。`make test` 通過 643 項 Python 與 5 項 C++ 測試。原始批次、單例和重試保存在 `resumed/check42` 及其子目錄 `fragment` 和 `vertex`，額外對照的錄檔與事件存於 `resumed/check42/controls.tar.zst`，已解壓比對。

### 2026-12-21 台灣時間 21:36，GLES 細分著色器的跨區塊讀取與 Vulkan 原生差異

- **暫停與修正**　21:06:22，GLES 第 200 批第 11 筆 `dEQP-GLES31.functional.tessellation.invariance.one_minus_tess_coord_component.triangles_fractional_odd_spacing_ccw` 暫停。單例重現時，原廠呼叫區塊在 `glUnmapBuffer` 的布林回傳值後結束，長度為 2,097,149 bytes。其後省略 3 個對齊位元組，下一區塊從 `glBindTransformFeedback` 開始。MTK 將主執行緒的這種封包判成截斷。[修正讀取、播放及索引](https://github.com/cclwylin/MTKCarbon/commit/1fa102a64d9618bb55b83f06804f5f6a51372ed8) 後，僅在已知 GLES 封包邊界補回對齊，保留檔案偏移與 Vulkan 原有的檢查。新增原始檔、ZIP、截斷與錯誤參數測試，`make test` 通過 603 項 Python 及 5 項 C++ 測試。
- **單例核對**　原錄檔可完整索引 23,695 筆封包。32 次 transform feedback 映射合計 2,845,872 bytes，連同偏移與長度的 SHA-256 為 `34bf13780e272595ba09269886b5097fdb6a2d74eca6c130a9dfd26b59dc5447`。原生觀測、兩種錄製和 MTK 播放皆相同。原廠自播也取得相同資料，但第 23,170 次呼叫因 `glDisableiOES` 未實作而中止。MTK 錄製沒有完整影格可反向播放，維持 `NoReference`。
- **恢復與對照**　只重試第 11 筆，核對前 10 筆不變後歸檔暫停記號，21:34:53 從原檢查點恢復。原始批次、重試及單例保留在 `resumed/check41`。[36 筆獨立驗證](reports/gles31-tessellation-feedback.json.gz) 共 1,152 次映射、43,627,224 bytes，原生觀測、兩種錄製及 MTK 播放逐位元組一致。順時針及逆時針兩例都有跨區塊情形。正式第 200 批第 7 至 39 筆均為無可比讀回，另三例仍按原順序待驗。獨立結果未加入全量。
- **Vulkan**　[原生重測](reports/vk-mesh-emit-control-flow.json) 確認 `mesh_shader/00001792` 索引 1970 的 `emit_in_control_flow_bad_emit_last` 在 llvmpipe 上重現。原生、啟用繪製計時及開啟影像日誌三次都得到左藍右藍，預期為左藍右黑。相鄰索引 1969 三次均通過。保留原生 Fail，未交叉播放。新增 228 筆 Vulkan 交叉檢查中，115 筆無讀回，113 筆的原廠交叉與單例自播均在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作。MTK 播放兩份錄檔均符合原生，僅列單向。
- **快照後的 Vulkan 原生測試**　21:36:28 快照後，`mesh_shader/00026624` 又有 8 筆 `depth_only_*_position_components` 原生 Fail，累計增至 266 筆。關閉錄放層，[8 組配對重測](reports/vk-mesh-depth-components.json.gz) 分別執行原生、計時與輸出影像日誌三種模式。逐組核對 QPA 的網格著色器原始碼，差別僅在 `gl_Position` 的寫入方式。一次寫入完整向量的 8 例均通過，分開寫入 x、y、z、w 的 8 例均重現失敗，每張深度誤差遮罩的 64×32 個像素全部超過門檻。沒有繪製逾時，保留原生 Fail，不進交叉測試。原始批次及單例保存於 `resumed/check41/depth`。本段補充不回寫正式快照。

### 2026-12-21 台灣時間 21:03，Vulkan 描述元單向核對與 GLES 讀回

- **Vulkan**　相較 20:48:39，新增 408 筆交叉檢查，其中 141 筆無讀回。其餘 267 筆的原生、兩種錄製與 MTK 播放兩種錄檔的讀回雜湊均相同。原廠播放 MTK 錄檔與單例自播都在 `vkGetDescriptorSetLayoutSizeEXT` 回報未實作。逐筆保留 `cross_error` 並僅列單向，沒有新增範本載入錯誤。原生工作已從 `memory_model` 進入 `mesh_shader`。
- **GLES**　新增 568 筆交叉檢查。336 筆雙向相同，涵蓋 1,552 張影像及 64 筆共 4,194,304 bytes 的非影像讀回。其餘 232 筆無讀回，包含上輪快照後修復的第 189 批 FBO 案例。獨立對照未計入全量。進度、暫停、階段及報告相關的 43 項測試通過。
- **工作區保存**　為保留交叉錄放空間，將 `resumed/vk-resolve-layout` 和 `resumed/vk-use-after-msaa` 舊單例診斷中與各自 `native.raw` 相同的 32 份讀回檔，分別封存到原目錄的 `matching-readbacks.tar.zst`。原生及兩份相異的讀回原檔均留在原處。解壓核對全部 42 份 SHA-256 一致，釋出約 965 MiB。索引位於 `resumed/check40/scratch-compression.json`。可在各目錄用 `tar --zstd -xf matching-readbacks.tar.zst` 還原。全量批次與原始錄檔未變。

### 2026-12-21 台灣時間 20:48，GLES 緩衝區寫入與 Vulkan 描述元回歸

- **首個暫停案例**　20:15:46，GLES 第 185 批第 22 筆 `dEQP-GLES3.functional.buffer.map.write.map_read.array_full` 暫停。單例重現時，MTK 播放原廠錄檔的 1,019 bytes 與原生相同，但觀測器未辨識映射範圍，回報 `WrongLength`。MTK 錄製時也缺少無繪圖讀回所需的初始化，回報 `typed readback before graphics or compute setup`。[修正錄製、播放及驗證](https://github.com/cclwylin/MTKCarbon/commit/70fba40c4e3a96b133efaee9d6a688dc8cd7ccf4) 後，完整寫入及部分寫入均檢查整個緩衝區。部分寫入從偏移 17 更新 501 bytes，其餘資料來自初始配置。重新綁定為頂點或索引緩衝區前，也會套用兩種複製目標的映射寫入。
- **正式續跑**　僅重試第 22 筆，前 21 筆不變。原始與重測的原生結果、獨立觀測、MTK 錄製時及兩向播放的 SHA-256 都是 `67c28a04411e3a909f2c4d34533773dcf7702a0126d315d33cfed82372d56a57`。確認讀寫順序、範圍與存取旗標後歸檔原暫停記號。20:37:02 恢復 Vulkan 原生及交叉工作，20:37:52 恢復 GLES 交叉工作。原生 GLES 先前已完成。正式第 22 至 61 筆共 40 例都已通過雙向比對，與獨立重測逐筆一致。原批次、重測結果及暫停記號保存在工作區 `resumed/map39`。
- **明確寫回範圍**　獨立測試 `write.explicit_flush.array_all` 與 `array_partial` 時，錄製端缺少已寫回的資料，播放端也無法解析原廠的 `0x02020001` 封包。[補上 glFlushMappedBufferRange 錄放](https://github.com/cclwylin/MTKCarbon/commit/f1cdc374480c231e86728f805d95249d535eced8) 後，比對 16 例共 32 次寫回，兩種錄檔的物件、目標、相對偏移、長度及 12,920 bytes 資料均一致。40 張影像與原生相同。另以三種除錯模式核對 27 次預期錯誤，均無寫入或讀回。
- **驗證範圍**　[82 個獨立對照](reports/gles3-buffer-map-writes.json.gz) 包含 32 例映射讀回與 50 例繪圖，共 220 張影像，每向含緩衝區合計 6,997,808 bytes。原生、MTK 錄製時及雙向播放逐位元組一致，獨立重測不加入全量統計。維持 Mesa 單次直接繪製超過 5 秒才標為 `SlowTimeout` 的規則。
- **Vulkan 再次暫停**　20:40:06，`binding_model/00006079` 索引 6092 的 `sparse_binding_buffer.robust.buffer_access.compute_comp` 觸發暫停。原廠播放 MTK 錄檔及自播分別在第 52、57 次呼叫回報 `vkGetDescriptorSetLayoutSizeEXT` 未實作。此案例只有一個計算著色器，沒有未使用程式的標記。從 GLSL 的比較及迴圈推算預期值為 44。兩次錄製及 MTK 播放兩份錄檔的讀回均為原生的 `(44, 0, 0, 0)`。[加入固定程式判定及單例自播核對](https://github.com/cclwylin/MTKCarbon/commit/4223599deadb84a9edb8c9bad69eaac46050eda6) 後，保留原批次，逐例重試 25 筆。兩種原廠播放均在同一查詢中止，MTK 播放均與原生相同，仍記為 `cross_error`，僅列單向。其餘 7 筆未變。另核對三種緩衝區的 429 個 robust 原生案例，240 例有讀回，150 例無讀回，39 例 `null_descriptor_size.*_storage_texel_buffer` 原生 Fail 均與既有批次一致。[單例驗證紀錄](reports/vk-descriptor-robust.json.gz)
- **Vulkan 錄放修正**　相鄰獨立案例 `single.compute_maintenance5` 及 `single.non_buffer_aligned` 缺少 `pNext` 1000470000，`ycbcr_sampler.compute_comp` 缺少 1000156004 及轉換物件。另因播放器只接受單一描述元的大小，拒絕多平面影像。[補上功能結構、轉換物件及播放裝置的格式查詢](https://github.com/cclwylin/MTKCarbon/commit/2aa77668eb76cf25be8e2899504aa1007c8c0536) 後，兩個 Maintenance 5 案例與 [52 個 YCbCr 對照](reports/vk-descriptor-ycbcr.json.gz) 中有讀回的 32 例，MTK 播放兩種錄檔均符合原生，原廠自播與交叉播放仍在版面大小查詢中止。其餘 20 例無讀回。核對 64 組轉換物件及對應的 512 或 768 bytes 描述元。兩份驗證紀錄有 4 個計算案例重疊，均未加入全量統計。
- **恢復與保存**　核對重試的原生雜湊、著色器、兩種錄製及自播結果後，歸檔第二個暫停記號，20:47:21 從檢查點恢復。原批次及單例資料留在 `resumed/map39/vk`。將舊診斷目錄 `vk-use-after-msaa` 與 `vk-resolve-layout` 的四份 `events` 和兩份 `data-*` 中間檔改存 gzip，逐檔解壓核對 SHA-256 後釋出約 167 MiB。清單保存在 `resumed/map39/scratch-compression.json`。最終 `make test` 通過 599 項 Python 和 5 項 C++ 測試。
- **快照後的 GLES 修正**　20:48:44，第 189 批第 7 筆 `color0.rgb_unsigned_int_10f_11f_11f_rev` 觸發暫停，20:52:50 重試後恢復。20:53:01 同批第 21 筆 `color0.depth_component32` 重現同類問題。原生與原廠錄製的 FBO 初始化均收到預期的 `GL_INVALID_OPERATION`，MTK 播放器卻拒絕該呼叫。另從 59 個原生色彩附件對照找到兩種未指定大小的 sRGB 格式，預期為 `GL_INVALID_ENUM`。[修正錄放](https://github.com/cclwylin/MTKCarbon/commit/8718b3a74c868957030d77c02f89ff989907b6a8) 後，錄製端依 GLES 版本與擴充功能記錄錯誤，保留原有紋理尺寸及應用程式的錯誤狀態。播放端仍逐筆核對實際驅動錯誤碼。
- **重試及對照**　兩次均僅重試該筆，核對前 6 筆和前 20 筆未變，再分別歸檔暫停記號。原始批次及重試結果保存在 `resumed/map39/fbo` 與其 `depth` 子目錄。20:55:27 恢復後，正式批次第 7、21、50、52 筆均為無讀回，未再拒絕呼叫。[57 個 GLES 2、3 獨立對照](reports/gles-fbo-texture-probes.json.gz) 的原生、兩種錄製 QPA 均通過，MTK 事件與原廠錄檔的 64×64 紋理配置封包逐位元組一致，其中 24 筆含預期錯誤。這些測試沒有完整影格可供反向播放，不計入雙向相同。修正後 `make test` 通過 601 項 Python 和 5 項 C++ 測試。以上快照後結果未加回 20:48:39 的統計。

### 2026-12-21 台灣時間 20:11，Vulkan 稀疏緩衝區與 GLES 負向驗證

- **Vulkan 原生中斷已解決**　`memory/00005632` 索引 5792 的 `memory.requirements.core.buffer.sparse` 在 Mesa 25.0.7 的 Gallium 追蹤下重現 SIGBUS。追蹤檔停在第 105 次呼叫 `buffer_subdata`，長度為 0，仍在傾印資料。相同驅動、同一原生測試關閉追蹤即可完成。[逐例比對](reports/vk-sparse-buffer-requirements.json.gz) 確認四組共 16 個稀疏緩衝區需求案例全部重現，32 個一般緩衝區、稀疏影像和多平面影像對照維持追蹤均通過。[僅這 16 例沿用既有 QPA 計時上界](https://github.com/cclwylin/MTKCarbon/commit/a55ba999f70f90155276a4a1dee070074a065db9)，單例上界至多 152 毫秒。此上界只可排除慢繪製。獨立觀測全為 Pass、零讀回。20:02:38 正式重試僅更新索引 5792，前 160 筆及既有重試紀錄未變，QPA 上界 51,206,496 ns。原生全量現已通過這 16 例。
- **GLES 屬性與區塊綁定**　[補上負向綁定的錄放檢查](https://github.com/cclwylin/MTKCarbon/commit/e66cf4d62594db6b8d1b837a67188452a3a5d74e)，核對播放端物件類型、屬性上限與 uniform block 索引。dEQP 將查到的 90 傳入區塊索引，實際綁定點為 0。[6 個獨立對照](reports/gles31-negative-bindings.json.gz) 共 27 次錯誤，三方 QPA 訊息一致。確認上一輪位置查詢及本次 Vulkan 中斷均已解決，20:03:02 歸檔原暫停記號後續跑。
- **GLES uniform**　20:03:05 第 175 批第 37 筆 `callbacks.shader.uniformf_invalid_program` 因預期的 `GL_INVALID_OPERATION` 暫停。位置 -1 在已綁定程式時可以是合法空操作，無程式時會出錯。[核對程式、位置、實際連結型別與元素數量](https://github.com/cclwylin/MTKCarbon/commit/af2370470826420eed036a7ca3028c2677330070)，拒絕的寫入不更新播放端紀錄。[75 個單例](reports/gles31-negative-uniforms.json.gz) 共 90 次位置查詢、606 次寫入呼叫，其中 486 次為預期錯誤。非空指標正規化後，錄製封包及緊接的 `glGetError` 與原廠相同。正式僅重試第 37 筆，前 36 筆不變，無讀回。20:07:18 歸檔記號後續跑。
- **Transform Feedback**　[修復狀態、物件名稱、陣列及 varying 查詢的負向錄放](https://github.com/cclwylin/MTKCarbon/commit/f138cfe7e67adbaf9a3f5c33f88258393124865d)。[27 個獨立案例](reports/gles31-negative-feedback.json.gz) 的 78 次錯誤逐條核對。原廠錄製 `delete_transform_feedbacks`、`transform_feedback_varyings` 在三種模式均會因未使用的輸入陣列而崩潰。只對這兩個負向案例的原廠錄製，於數量 -1 或比實測上限多 1 時將未使用的陣列改為 NULL，保留其餘參數、順序和錯誤。這 6 例為調整後的對照，27 例均無讀回。正式流程逐檔獨立播放。另以同一 Python 行程連播時，`get_transform_feedback_varying` 訊息文字相同但識別碼 1 與錄檔 2 不同，仍嚴格拒絕。兩個正常繪圖對照共 40 張影像與 20 次映射，每向回饋資料 37,216 bytes，原生、MTK 即時及雙向播放的雜湊一致。
- **驗證紀錄**　原批次、重測結果與兩個已解決的記號留在工作區 `resumed/sparse38` 及其 `uniform` 子目錄。單獨驗證未加入全量統計。Mesa 單次直接繪製超過 5 秒才標為 `SlowTimeout`。本輪 `make test` 通過 584 項 Python 及 5 項 C++ 測試。
- **工作區保存**　快照後將舊診斷目錄 `resumed/vk-use-after-msaa/big2` 和 `resumed/vk-resolve-layout` 的 `optimized/173749`、`fixedlarge/173747`、`expanded/173747` 四份 `events` 中間檔改存 gzip，逐檔解壓核對 SHA-256 後釋出約 387 MiB。清單保存在 `resumed/sparse38/scratch-compression.json`。原錄檔、讀回與批次均保留。

### 2026-12-21 台灣時間 19:29，GLES 3.2 著色器與 Vulkan 可變及推送描述元

- **GLES 立方體陣列與緩衝區紋理**　18:50:53 第 170 批第 8 筆 `texture.format.unsized.alpha_cube_array_pot` 暫停。交叉環境隱藏部分 Mesa 擴充後，GLSL ES 降為 3.10，觀測與兩次錄製都未能編譯 3.20 著色器。[保留這些案例的原生擴充並補上紋理緩衝區錄放](https://github.com/cclwylin/MTKCarbon/commit/f58dfce9f2693ecda0a592699eb38ab9c0b7559d) 後，首例 12 張 64×64 影像每向 196,608 bytes，原生、MTK 錄製時及雙向播放均一致。正式重試只更新第 8 筆，前 7 筆未變。[88 個獨立繪圖對照](reports/gles31-texture-formats.json.gz) 共 352 張影像，每向 5,313,600 bytes。另 6 例純查詢無影像。
- **Vulkan 可變描述元**　同時停在 `binding_model/00005375` 索引 5386–5417。首例 `mutable_descriptor.compute_comp_type_mask1` 單獨重跑時，MTK 播放在第 25 筆不認得 `0x04000110`，錄製遇到 `pNext` 1000351002 未產生事件檔。[補上 vkGetDescriptorSetLayoutSupport 及巢狀類型清單](https://github.com/cclwylin/MTKCarbon/commit/73aa5655e9dfa83f156f66b2f41636ee7c96ee02) 後首例讀回 `uvec4(59,0,0,0)`。原廠播放 MTK 錄檔在第 58 筆、自播在第 61 筆回報 `vkGetDescriptorSetLayoutSizeEXT` 未實作。正式 32 筆逐例重試，核對三份 QPA 的著色器和預期比較次數、原生、兩次錄製及 MTK 播放兩份錄檔，原始雜湊皆未變。兩次原廠播放均確認同一限制，保留 `cross_error`，只列單向。19:07:36 續跑。[636 個原生對照](reports/vk-mutable-native.json.gz) 中 384 例符合預期，252 例無讀回。[43 個單例對照](reports/vk-mutable-descriptors.json.gz) 中 38 例單向、5 例無讀回，76 份錄檔匯出皆無錯誤或警告。
- **GLES 分離式著色器**　19:10:37 第 173 批第 34 筆 `separate_shader.validation.es32.varying.missing_input` 同樣因擴充被隱藏而編譯失敗。[保留該組原生設定](https://github.com/cclwylin/MTKCarbon/commit/22833918f22852f06156627f2533cb903557c782) 後，[40 個獨立案例](reports/gles31-separate-validation.json.gz) 的觀測與兩次錄製 QPA 均為 Pass，管線驗證回傳 GL_FALSE，繪製回傳預期的 GL_INVALID_OPERATION。這些案例沒有影像，錄放要求一幀時仍回報零幀。正式只重試第 34 筆，維持 `NoReference`，前 33 筆未變。19:13:05 續跑。
- **Vulkan 推送描述元**　[支援 Vulkan 1.4 核心指令及多種範本項目](https://github.com/cclwylin/MTKCarbon/commit/205456a30520dc18daaca5ed748ced14796daec0)。原本漏錄 `vkCmdPushDescriptorSet`，更新範本只支援兩個儲存緩衝區。現在逐項驗證型別、數量、範圍及位移，依播放端物件還原。PVRCarbon 2026 R2 錄製 `vkCmdPushDescriptorSetWithTemplate2` 時重複寫入資料指標，原廠讀取會誤判成指令。MTK 播放核對兩個指標，錄製只在無延伸鏈時改寫為語義相同的舊指令。若原廠自播另報未知指令，必須核對播放位置、重複欄位和原廠文字匯出的錯誤、最後指令都相符，且兩份原廠播放都確認配置查詢未實作，才列單向。[直接推送 6 例](reports/vk-push-descriptor.json.gz) 中 3 例雙向、3 例單向。[推送範本 30 例](reports/vk-push-template.json.gz) 中 16 例雙向、14 例單向，其中 7 例另有原廠載入錯誤。10 份變更單一位元組的測試副本均正確拒絕。
- **GLES 著色器負向呼叫**　19:14:24 第 175 批第 6 筆 `debug.negative_coverage.callbacks.shader.create_shader` 遇到 `glCreateShader(0xffffffff)`。MTK 先前拒絕了故意傳入的無效著色器類型。[錄製改採應用程式實際取得的錯誤，播放核對物件類型、錯誤欄位、緊接的 glGetError 和驅動結果](https://github.com/cclwylin/MTKCarbon/commit/c733999d54d736a4b10740fe54c1ad3b9001edea)，建立失敗時須回傳 0。[36 個負向對照](reports/gles31-shader-errors.json.gz) 共 111 次錯誤，12 個回呼案例的三方訊息逐條一致。[另 6 個程式二進位檔對照](reports/gles31-negative-binary.json.gz) 中已連結程式的原生與 MTK 長度為 3,391 bytes，原廠回報 0，少做過小容量測試及兩次錯誤匯入。分開核對實際執行的分支，匯入時只使用本機匯出並逐位元組核對的資料。42 例及兩例正常匯出、載入對照均無讀回。正式僅重試第 6 筆，前 5 筆未變。新列保留零幀、零讀回與 `NoReference`。19:22:32 續跑。
- **GLES 取樣器負向呼叫**　19:22:42 第 175 批第 20 筆 `callbacks.shader.gen_samplers` 因 MTK 拒絕負數數量而暫停。[保留負數數量的錯誤與輸出指標是否為空](https://github.com/cclwylin/MTKCarbon/commit/df0c3e341baa837eb2850c88f2dc75c3517d6e7b)，並補上超過紋理單位上限、無效名稱及參數的錯誤核對。播放只傳本機指標，驗證驅動結果與應用程式的 `glGetError`。另補上整數向量的 EXT、OES 別名，這台機器實測走 EXT。[57 筆單例](reports/gles31-sampler-errors.json.gz) 共 99 次錯誤，19 個回呼案例的 33 條訊息在原生與兩次錄製逐條一致。所有案例皆無讀回。正式僅重試第 20 筆，前 19 筆未變，維持 `NoReference`。19:27:08 續跑。
- **GLES 位置查詢**　19:27:20 第 175 批第 33 筆 `callbacks.shader.get_attrib_location` 把錯誤碼當作位置值。[分開核對錯誤欄位、回傳值和緊接的 glGetError](https://github.com/cclwylin/MTKCarbon/commit/28cbe6fd03009799e23be14e00446779bf79e79e)。屬性與 uniform 查詢共 6 個獨立案例，兩組回呼各 3 條三方相符。正式只重試第 33 筆，前 32 筆未變，無讀回。原批次在 `resumed/mutable37/location/original`。後續 `bind_attrib_location` 與 `uniform_block_binding` 的獨立預查仍有錯誤，未計入全量。
- **目前暫停**　Vulkan 原生第 `memory/00005632` 批索引 5792 的 `dEQP-VK.memory.requirements.core.buffer.sparse` 於 19:28:22 發生 SIGBUS。保留原批次於 `resumed/mutable37/location/memory`，以 `--retry-incomplete` 單例重跑 0.066 秒仍退出 -7，保留 `Interrupted`。未計入 Pass 或繪製逾時。原生已處理數含此筆。暫停記號仍指向已修的 GLES 位置查詢，須先處理 Vulkan 原生中斷，再確認階段、記號與鎖才可恢復。
- **保存與測試**　原始批次及四次已解決的暫停記號分別保存在工作區 `resumed/mutable37` 與其 `separate`、`debug`、`sampler` 子目錄。獨立對照未納入全量。維持 Mesa 單次直接繪製超過 5 秒才列 `SlowTimeout`。為避免觸及磁碟保護門檻，將 `vk-use-after-msaa/big2` 和 `vk-resolve-layout` 的 `fixedlarge/173747`、`expanded/173747` 共三個舊 `data-*` 中間檔改存 gzip，解壓核對 SHA-256 後釋出約 294 MiB。清單位於 `resumed/mutable37/scratch-compression.json`，原錄檔及正式批次保留。`make test` 通過 547 項 Python 與 5 項 C++ 測試。

### 2026-12-21 台灣時間 18:47，GLES 間接繪製與 Vulkan 描述元、記憶體重試

- **GLES 3.1**　18:15:29 在第 164 批第 39 筆 `draw_indirect.negative.command_bad_alignment_1` 暫停。這個負向測試故意讓 `glDrawElementsIndirect` 的位移為 1 byte，預期收到 `GL_INVALID_VALUE`。MTK 過早拒絕指令。[修正錄放](https://github.com/cclwylin/MTKCarbon/commit/352e6b2e642eced906a29380c7669f3304a197a2) 後會核對實際緩衝區狀態、驅動回傳的錯誤和後續 `glGetError`，避免映射無效範圍或解參照未繫結的用戶端指標。
- **讀回驗證**　[13 個負向與 11 個正向對照](reports/gles31-indirect.json.gz) 中，負向案例的原生與兩次錄製 QPA 均為 Pass。排除用戶端指標值後，指令和錯誤封包與原廠一致，含 3 次 `GL_INVALID_ENUM`、3 次 `GL_INVALID_VALUE` 和 7 次 `GL_INVALID_OPERATION`。這些案例未產生完整畫面，要求一幀的指令仍回報 0 幀，正式資料全列 `NoReference`。正向案例共 29 張影像，每方向 1,670,400 bytes，原生、MTK 錄製時與雙向播放逐位元組一致。正式重試只改第 39 筆，前 38 筆未變，18:37:57 續跑。
- **Vulkan 描述元**　[5 組 max 對照](reports/vk-max-bindings.json.gz) 分別依 sampler 與 resource 數量較大者驗證第一個整數。18:39:31 在 `binding_model/00005277` 的索引 5288、`multiple.compute_comp_buffers1_sets1` 暫停。[新增逐例檢查](https://github.com/cclwylin/MTKCarbon/commit/28d9953dc2568dd481a3a7fcee0ac6132148ec4f) 從三份 QPA 識別實際執行的著色器，核對原始碼雜湊並依迴圈步長計算預期比較次數。首例 16 bytes 為 `uvec4(94,0,0,0)`，原生、兩次錄製及 MTK 播放兩種錄檔均吻合。PVRCarbon 播放 MTK 錄檔在第 54 筆、自錄自播在第 58 筆都回報 `vkGetDescriptorSetLayoutSizeEXT` 未實作。正式只重試首例，保留原始雜湊與 `cross_error`。[19 個 multiple 對照](reports/vk-multiple-descriptors.json.gz) 中 14 例僅單向，5 例無讀回。
- **Vulkan 原生**　`image/00006400` 索引 6562 的 `concurrent_copy` 發生 `ResourceError`。用該批前 163 例重跑三次，其中兩次重現，一次虛擬位址空間峰值距 4 GiB 上限僅 448 KiB。原限制下獨立單例 4/4 Pass。限制配置器區域數只用於對照，正式設定未變。[單例重試](https://github.com/cclwylin/MTKCarbon/commit/ca915720d6569550020b33dbd93a89cf962c80f3) 於 0.384 秒通過，原錯誤留在 `retries.previous`，其餘列逐一核對未變。這筆仍待交叉驗證。[記憶體觀測與重試紀錄](reports/vk-concurrent-copy.json)
- **續跑與保存**　原始批次及兩次暫停記號均保留在工作區 `resumed/gles31-indirect36`。18:45:24 從既有檢查點恢復。GLES 原生已完成，其餘三個工作各自持鎖。維持 Mesa 單次直接繪製超過 5 秒才列 `SlowTimeout` 的規則，獨立對照均未加入全量。`make test` 通過 507 項 Python 與 5 項 C++ 測試。為保留磁碟空間，將舊診斷目錄 `resumed/vk-resolve-layout/optimized` 中 173747–173749 的三個 `data-*` 中間檔改存 gzip，解壓核對 SHA-256 後釋出約 448 MiB。雜湊保存在 `resumed/gles31-indirect36/scratch-compression.json`，原錄檔、讀回及正式批次均保留。

### 2026-12-21 台灣時間 18:13，Vulkan 嵌入式不可變取樣器

- **暫停與重現**　17:59:47 停在 `binding_model/00004836` 的索引 4876–4878，首例為 `descriptor_buffer.sparse_binding_buffer.embedded_imm_samplers.compute_comp_buffers1_samplers1`。三例單獨重跑都在 `vkGetPhysicalDeviceFeatures2` 遇到不支援的 `VkPhysicalDeviceMaintenance4Features`，MTK 播放在第 12 筆中止，錄製也沒產生事件檔。三筆原生各讀回 16 bytes，第一個整數分別為 1、16、16，其餘三個皆為零。
- **[錄放修正](https://github.com/cclwylin/MTKCarbon/commit/d4dd6578e797dcc2b45e3b22e0ce2cc0ae5f02ce)**　補上 Maintenance4、Maintenance6 及 8 個描述元緩衝區指令。錄製時保留映射位置與位移，播放時核對配置大小及繫結位移，在目前的裝置重新產生描述元。若後續上傳包含原描述元，只在逐位元組核對重疊範圍後才換成播放端的值。原廠工具可匯出首三例的全部 6 份錄檔，未報錯誤或警告。
- **原廠限制**　PVRCarbon 2026 R2 播放 MTK 錄檔在第 54、69、69 筆回報 `vkGetDescriptorSetLayoutSizeEXT` 未實作，播放自己的錄檔也在第 57、72、72 筆回報相同錯誤。[逐例驗證](https://github.com/cclwylin/MTKCarbon/commit/1963ecc046077776f3edfd98afb44127abf99e02) 要求兩次錯誤都來自單例且無額外錯誤，原生、兩次錄製及 MTK 播放兩份錄檔都須符合 CTS 預期。保留 `cross_error`，只計原廠錄製至 MTK 播放。這項判定限於已核對的 `embedded_imm_samplers` 組合，其他指令或缺少驗證仍會暫停。
- **重測與續跑**　[78 個獨立對照](reports/vk-embedded-samplers.json.gz) 中，68 例有讀回，兩種錄檔各 1,088 bytes 均經最終版 MTK 播放器逐位元組核對，10 例無讀回。獨立對照未加入全量。正式重試僅處理原三筆，確認原始雜湊未變後於 18:10:58 續跑。原始批次與暫停記號保留在工作區 `resumed/vk-embedded35`。另修正核對進度期間批次更新造成的暫時性摘要不符。`make test` 通過 487 項 Python 和 5 項 C++ 測試。

### 2026-12-21 台灣時間 17:52，GLES uniform 陣列與緩衝區映射

- **GLES2 查詢**　17:18 第 147 批第 53 筆 `uniform_api.value.initial.get_uniform.basic_array.float_vertex` 暫停。單例原生與兩次錄製的 QPA 都是 Pass。原廠只在 `u_var[0]` 留下浮點零，後兩個元素的查詢封包都缺值。播放器現在核對連結後的型別、陣列範圍、位置與寫入紀錄，用兩種預填值檢查實際查詢結果。遇到明訂 binding 的 sampler 不直接假定預設為零。這 30 例只有查詢且沒有可比影像，正式結果均為 `NoReference`。
- **GLES 繪圖**　獨立對照另發現 MTK 漏錄多分量無號整數 uniform，導致 12 例影像不同，也不支援列主序矩陣。[修正錄放與查詢](https://github.com/cclwylin/MTKCarbon/commit/5fe28b73c4962a9dff1c36eeb467c26a7df69c33) 後，以 531 個原廠錄檔檢查 2,941 次查詢，包含 1,144 次省略值。56 例繪圖共 229,376 bytes，原生、MTK 錄製時及雙向播放逐位元組一致。另重播先前 60 例 `layout_binding`，272 張影像與原生相同。[獨立驗證紀錄](reports/gles-uniform-arrays.json.gz)
- **GLES3 映射讀回**　17:43 第 149 批第 23 筆 `buffer.map.read.map_write.array_full` 暫停。原生與 MTK 播放的 1,019 bytes 原已相同，觀測器只辨識 `glBufferSubData` 上傳，無法驗證先映射寫入再讀回的流程。[修正錄放與驗證](https://github.com/cclwylin/MTKCarbon/commit/41d7890440d66d98dd5489d6a61107c1c4e72f23) 後，核對同一目標、緩衝區與配置，按順序執行實際寫入、解除映射及完整或部分讀回。獨立測試涵蓋 16 例 `map_write`、16 例 `sub_data` 和 72 例 `usage_hints`，每方向 97,688 bytes 均與原生相同。[逐例雜湊與映射紀錄](reports/gles3-buffer-map-reads.json.gz)
- **續跑**　兩次只重試各批暫停的那一筆，前 52 筆與前 22 筆分別保持原樣。第 149 批以原始 SHA-256 核對原生、型別觀測、MTK 錄製時與兩向播放，五份相符才補登讀回範圍。原始批次和暫停記號分別保存在工作區 `resumed/gles-uniform34` 與 `resumed/gles3-mapwrite34`。17:50 從原檢查點恢復。最終 `make test` 通過 480 項 Python 與 4 項 C++ 測試。獨立重測均未加入全量統計。

### 2026-12-21 台灣時間 17:16，Vulkan 緩衝區裝置位址與原廠漏錄

16:43:15 在 `dEQP-VK.binding_model.buffer_device_address.misc.copy_struct` 暫停。首批 48 例共用一份 MTK 錄檔，原廠播放器在首例收到 SIGSEGV，整批未取得反向讀回。首例單獨錄製和原廠自錄自播均重現。兩份錄檔的著色器相同，16 bytes 的 SSBO 在位移 8 存放錄製時另一個緩衝區的位址。llvmpipe 未提供 `bufferDeviceAddressCaptureReplay`，播放時實際位址改變。獨立診斷只替換該欄位便能讀回正確結果，此診斷未列入全量。

[測試環境修正 b861665](https://github.com/cclwylin/MTKCarbon/commit/b8616651afd9e8c44a750af6fb6fea3023111fdb) 僅對全量交叉測試的 `binding_model.buffer_device_address` 批次啟用。Linux x86-64 lavapipe 的觀測層用 `VK_EXT_external_memory_host` 在原生、兩種錄製及兩向播放配置相同位址。每次核對實際裝置位址、綁定位移、配置及查詢順序，保留完整上傳資料和讀回。配置衝突或任何階段無法核對時即報錯。原廠對 64 bytes 非頁面對齊位移有警告，已保留測試指定的位移並限制一份配置只綁一個緩衝區。報告另列固定位址的雙向相同數量。**原廠在任意位址下播放仍可能崩潰。**

原廠錄製、MTK 播放另有 4 例讀回不同。索引 15、52、64 的 64 個 32 位元整數由全 1 變全 0。原廠 `compare` 會漏錄重用緩衝區的寫入，改用 `page_guard` 後，4 批對照中的代表案例均錄齊 4 次寫入。全量採用讀寫同步。索引 13 會輸出實際位址，兩種起始位址各自跑完 48 例，只有此例隨位址改變。兩次均核對 16 bytes 內的基底、零值及基底加 512 的低 32 位元，並在每次測試內逐位元組比對。

[驗證紀錄](reports/vk-bda-placement.json.gz) 含前後 48 筆及獨立對照。原批次與深度 2、3 的 8 例，五階段及原廠自播均與原生相同。單獨取消 MTK 播放端的固定位址後，56 例中 55 例完全相同，僅索引 13 的位址改變。獨立測試均未另計。464 項 Python 及 4 項 C++ 測試通過。原批次與暫停記號保存在 `$WORK/resumed/vk-bda-copy-struct33/original/`。正式批次逐例重試 48 例均雙向一致，舊結果全數保留在 `previous`，17:14:07 歸檔暫停記號並續跑。

### 2026-12-21 台灣時間 16:41，GLES 3.1 貼圖參數、上傳及儲存配置

16:17:39 第 138 批第 34 筆 `dEQP-GLES31.functional.debug.negative_coverage.callbacks.texture.texparameteri` 暫停。測試刻意使用無效貼圖目標，原生通過，MTK 播放器卻拒絕原廠記錄的 `GL_INVALID_ENUM`。[修正 d5c5d37](https://github.com/cclwylin/MTKCarbon/commit/d5c5d37397b8d33b56647cf90237fd1d8a1778b7) 支援六種參數呼叫，核對向量長度、壓縮區塊、3D 貼圖範圍、像素緩衝區及不可變儲存狀態。錄製器保留應用程式緊接著取得的錯誤，播放時重做呼叫並核對 Mesa 的錯誤碼。

另在 `compressedteximage3d_invalid_width_height` 找到環境差異。交叉測試隱藏擴充後，Mesa 降至 GLES 3.1，先因立方體陣列目標回傳 `GL_INVALID_OPERATION`。保留原生 GLES 3.2 後，驅動檢查到 ETC2 資料長度不符並回傳預期的 `GL_INVALID_VALUE`，三種模式均通過。

[獨立驗證](reports/gles31-negative-texture-transfers.json.gz) 含 callbacks、log、get_error 各 64 例。192 例的原生與兩種錄製 QPA 均通過，MTK 播放原廠錄檔時核對 1,425 筆預期錯誤。原廠播放 MTK 的獨立指令檔均完成，按錄製註記略過失敗呼叫。忽略指標位置後，714 組參數封包有 660 組相同，另 54 組將無效操作未使用的向量歸零。723 組貼圖傳輸與配置封包中有 720 組相同，另 3 組省略被拒絕呼叫未使用的 192 bytes。錯誤碼均相同，沒有影像讀回，保留 `NoReference`。

6 個正向對照共 67 次讀回、456,192 bytes，修正前後原生、MTK 即時及兩向播放逐位元組相同。原廠在最後讀回後另有 5,760 筆邊框色歸零，MTK 沒有錄到這些重設。獨立重測未加入全量。461 項 Python 和 3 項 C++ 測試通過。原批次及暫停記號保存在 `$WORK/resumed/gles31-texparameter32/original/`。只重試第 34 筆，前 33 筆未變，16:39:17 歸檔暫停記號並續跑。16:40:22 核對時全量已經過本組 61 例，均無讀回。

### 2026-12-21 台灣時間 16:16，GLES 3.1 幾何著色器的圖元類型檢查

15:47:04 在第 134 批第 54 筆 `dEQP-GLES31.functional.geometry_shading.negative.type_points_primitive_lines` 暫停。著色器宣告接收點，測試刻意用線段繪製。MTK 播放器只接受無效管線引發的繪製錯誤，因而拒絕此處有綁定程式的 `GL_INVALID_OPERATION`。錄製器也漏掉四種鄰接圖元模式，影響同組 16 例。[修正 74fd561](https://github.com/cclwylin/MTKCarbon/commit/74fd5613ca8a1e0c1fee10bc1857be10ed3311e4) 讓錄製器保留應用程式緊接著取得的錯誤。播放時查詢實際程式的 `GL_GEOMETRY_INPUT_TYPE`，確認圖元不相容且查詢無錯，再執行繪製並核對 Mesa 的錯誤碼。

[獨立驗證](reports/gles31-geometry-primitives.json.gz) 涵蓋 44 個負向案例，原生與兩種錄製的 QPA 均通過。每例的繪製及錯誤查詢封包共 52 bytes，和原廠逐位元組相同。原廠錄檔在 MTK 播放時均重現預期錯誤。反向驗證使用相同 EGL 設定封裝 MTK 的指令，移除暫用的換幀指令後交給原廠播放，44 份均播完。原廠播放器會跳過錄製時已失敗的繪製，自播也是如此，之後才在 `glDisableiOES` 回報未實作。這些測試沒有影像讀回，均維持 `NoReference`。另 5 個正向對照共 44 次讀回、21,841,380 bytes，原生、MTK 錄製當下及兩向播放逐位元組相同，修正前後一致。獨立驗證不加入全量。

440 項 Python 和 3 項 C++ 測試通過。原批次及暫停記號備份於 `$WORK/resumed/gles31-geometry-negative31/original/`。只重試第 54 筆，前 53 筆未變。16:14:07 歸檔暫停記號並續跑。全量佇列已經過同組 41 例，均無讀回。GLES 原生已完成，Vulkan 原生及兩個交叉工作持續執行。

### 2026-12-21 台灣時間 15:45，Vulkan 稀疏頂點緩衝區與裝置產生命令

15:10:55 在 Vulkan 原生批次 `dgc/00002304.json.gz` 的索引 2349 `dEQP-VK.dgc.ext.graphics.misc.sparse_vbo_token` 暫停。原批次收到 SIGSEGV，單例啟用 Gallium 追蹤收到 SIGBUS，不載入錄放層且停用追蹤時通過。相鄰 4 例開關追蹤的結果均相同。只讓這一例使用既有的 QPA 計時上界，檢查點重試的上界為 384,470,270 ns，足以排除單次直接繪製超過 5 秒。沒有用整例時間判定 `SlowTimeout`。

[修正 7571816](https://github.com/cclwylin/MTKCarbon/commit/7571816b988739a551a9fa44e85fae7186c16f17) 同時處理了單例交叉測試的兩個問題。原廠錄檔省略頂點 token 的綁定資訊，原廠自播在 `vkCreateIndirectCommandsLayoutEXT` 提早結束，沒有讀回。MTK 播放器只在存活的同一 layout 圖形管線能唯一判定綁定點時才還原。反向錄製補齊 token 後，原廠播放仍因映射資料中的頂點裝置位址未重定位而中止。對這種只有一個序列、由主機寫入且頂點綁定不變的命令，MTK 錄製器改用 `vkCmdBindVertexBuffers2` 記錄同一個稀疏緩衝區、大小 64 及步幅 16。繪製仍由 `vkCmdExecuteGeneratedCommandsEXT` 讀取偏移 16、步幅 32 的 DRAW。兩份錄檔指令編排不同。原廠播放器直接播放新錄檔，無需輔助轉址層，回報零錯誤、零警告。

[獨立重測](reports/vk-dgc-sparse-vertex.json.gz) 核對原生、兩邊錄製、兩向播放及 MTK 自播。稀疏案例的 2 × 2 RGBA8 影像共 16 bytes，全部逐位元組相同，修正前的原廠錄檔也能由 MTK 正確播放。另有 4 個 DGC 計算控制案例雙向相同。434 項 Python 與 3 項 C++ 測試通過。原批次、暫停記號與原始摘要保存在 `$WORK/resumed/vk-dgc-sparse30/original/`。原生僅重試第 46 筆，前 45 筆未變，舊結果保留於 `retries`。15:43:47 歸檔暫停記號並恢復三個未完成工作。這次獨立重測沒有加入全量交叉統計。

另有 10 例新增的原生 Fail，未載入錄放層、分別開關 Gallium 追蹤各自重測，結果相同。6 例 `conditional_ignore.trace_rays*` 預期輸出 1，實得 0。4 例 `descriptor_indexing.misc.misc_common_nonuniform_index_arraysize_*` 的 QPA 僅記錄 Fail，尚未確定底層原因。均保留原生失敗，不送交叉。

### 2026-12-21 台灣時間 15:06，GLES 3.1 大型間接繪製

GLES 原生篩選在 14:50:08 完成 100,708 例，其中 94,942 例 Pass，3 例為 `SlowTimeout`。14:51:51 交叉測試在第 126 批第 53 筆 `dEQP-GLES31.functional.draw_indirect.compute_interop.large.drawelements_separate_grid_1000x1000_drawcount_1` 暫停。兩邊錄製均通過，但 MTK 播放器拒絕 1001 × 1001 的直接計算派送，原廠播放器則在測試工具的 1,536 MiB 虛擬位址空間限制下崩潰。原廠自播也能重現。保留兩份原錄檔，將上限改為 2,048 MiB 後，原廠播放兩份錄檔都與原生 57,600 bytes 完全相同。

[修正 abb0a54](https://github.com/cclwylin/MTKCarbon/commit/abb0a5495d4aa047c2deabb6a1be8709ff197ea8) 在直接派送超過 512 × 512 個工作群組時查詢已連結程式的工作群組大小，僅在 z 為 1 且每組為 1 × 1 × 1 時允許最多 1,572,864 組。另在 1200 × 1200 案例重現空白 SSBO 配置 92,313,664 bytes 被拒及原廠錄製記憶體不足。MTK 錄製僅將無初始資料的 SSBO 配置上限提高至 128 MiB，保留上傳限制。測試工具只對 `compute_interop.large` 提高原廠播放的虛擬位址空間上限及原廠錄製的常駐記憶體上限，後者從 768 改為 1,024 MiB。Mesa 單次直接繪製逾 5 秒略過的規則不變。

[獨立重測](reports/gles31-large-indirect.json.gz) 涵蓋這組原生通過的 46 例。60 次計算派送、24,144 次間接繪製的命令與實際索引均已核對。原生、MTK 錄製時讀回、兩向播放及 MTK 自播共比對 46 張影像、2,649,600 bytes，全部一致。433 項 Python 與 2 項 C++ 測試通過。原批次與暫停記號保存在 `$WORK/resumed/gles31-draw-indirect29/original/`。只重試第 53 筆，前 52 筆未變。15:05:26 歸檔暫停記號並恢復尚未完成的工作。全量檢查點的 46 例逐例雜湊均與獨立重測相同，獨立結果未重複計入。

### 2026-12-21 台灣時間 14:40，GLES 3.0 緩衝區重新綁定、映射讀取與複製

14:12:58 在 GLES 交叉批次 `00000112.json.gz` 第 33 筆 `dEQP-GLES3.functional.buffer.write.random.0` 暫停。首例先透過 `GL_PIXEL_UNPACK_BUFFER` 配置 12,899 bytes，改綁 `GL_ELEMENT_ARRAY_BUFFER` 後從偏移 7,535 寫入 2,778 bytes。範圍合法，但 MTK 播放器未保留這個物件的資料副本，拒絕了原廠錄檔的 `glBufferSubData`。10 個隨機寫入案例中，0、6、7、8、9 均重現同一問題。

[修正 ca61827](https://github.com/cclwylin/MTKCarbon/commit/ca618274ae88fd597207aada84aa23206e1f5934) 讓透過像素打包、解包與 uniform 目標配置的緩衝區在重新綁定後保留資料。寫入前先核對容量，更新內容後清除舊索引範圍。相鄰 16 個 `map.read.sub_data` 案例另以原生觀察器核對目標、偏移、長度、讀取旗標與實際映射內容，並檢查解除映射成功。這些案例有緩衝區讀回，影像數為零。另修正 `glCopyBufferSubData` 只接受兩個 copy 目標的限制，依 GLES 3.0 的 8 種綁定點查詢實際物件。

[獨立重測](reports/gles3-buffer-controls.json.gz) 共 145 例。10 例隨機寫入共 291 張，修正前保存的原廠錄檔重播也一致。16 例完整及部分映射共 12,160 bytes。119 例複製共 287 次呼叫、952 張。三組合計 20,398,464 bytes，原生、MTK 錄製時讀回及兩向播放逐位元組一致。獨立結果不加入全量。431 項 Python 與 2 項 C++ 測試通過。

原始批次與暫停記號保存在 `$WORK/resumed/gles3-buffer-write-random28/original/`。僅重試失敗的第 33 筆，29 張影像與原始參考值一致，前 32 筆未變。14:38:43 歸檔暫停記號並從檢查點恢復四個工作。全量的 10 例隨機寫入與 16 例映射讀取均已通過，逐例雜湊與獨立驗證相符。

### 2026-12-21 台灣時間 14:06，Vulkan 深度與模板附件清除

13:37:18 在 Vulkan `api/00230071` 暫停。索引 231099 的 `dEQP-VK.api.image_clearing.core.clear_depth_stencil_attachment.cube_layers.d16_unorm` 是同批 12 筆錯誤的首筆，單跑時 15 次讀回均正常。逐例重現後，實際觸發錯誤的是 231104、231105、231108、231109。這 4 例分別測試 D24/S8、D32/S8 的獨立深度與模板配置。MTK 播放器不認得原廠的 `0x04000175`，錄製器也遺漏 `vkCreateRenderPass2`，原廠播放器因而在建立 framebuffer 時找不到 render pass。

[修正 0dc862f](https://github.com/cclwylin/MTKCarbon/commit/0dc862f3da01603d355d77a0690f4af496a5b76d) 補齊核心與 KHR 的建立、開始、切換子通道及結束指令，並保留 `VkAttachmentDescriptionStencilLayout` 和 `VkAttachmentReferenceStencilLayout` 兩種 pNext 結構。新增 C++ 測試核對兩種建立指令的 312-byte 封包、巢狀結構與輸出 handle。另用兩個子通道的控制程式核對原廠錄檔中的 8 個指令，兩邊均可播放，無讀回且不計入全量。416 項 Python 與 2 項 C++ 測試通過。

[重測摘要](reports/vk-renderpass2.json.gz) 包含逐例及同批錄放。12 例共 212 次讀回，扣除長度欄位為 32,572,480 bytes。原生、兩邊錄製、兩向播放、修正前原廠錄檔重播和 MTK 自播均逐位元組一致。獨立重測不計入全量。原始批次與暫停記號保存在 `$WORK/resumed/vk-depth-clear-cube27/original/`。原檢查點僅重試 12 筆，均為雙向相同，先前錯誤已留在 `previous`，前 108 筆未變。14:06:08 歸檔暫停記號，從原進度恢復四個工作。

### 2026-12-21 台灣時間 13:36，第 102 批 GLES 3.1 程式連結

13:15:31 在第 20 筆 `dEQP-GLES31.functional.layout_binding.negative.sampler.sampler2d.binding_contradictory` 暫停。各著色器對同一 uniform 指定不同綁定位址，測試預期連結失敗。原廠以 `0x44D` 保存連結器訊息，MTK 播放器只接受成功的 `0x44C`，錄製器也將連結失敗標成不支援。[修正 ff6da1d](https://github.com/cclwylin/MTKCarbon/commit/ff6da1dabf53f77dbee1082b05c14c7f688730ea) 保存失敗封包，播放時核對 Mesa 實際連結狀態、訊息長度與內容。另修正 UBO 和 SSBO 的使用階段，原先只記錄運算著色器，漏掉頂點、片段、幾何及兩個曲面細分階段。

[獨立驗證](reports/gles31-program-link.json.gz) 的 12 個負向案例均重現原問題。修正後原生及兩種錄製的 QPA 通過，連結封包與原廠逐位元組相同，診斷訊息合計 1,964 bytes。另取建立程式至刪除程式的指令單獨交給兩套播放器，均完成播放。這 12 例和另 8 例介面查詢都無影像可比，保留 `NoReference`。14 個圖形程式中共修正 24 個區塊的階段遮罩，連同 4 個運算程式，18 份連結介面表均與原廠相同。6 個圖形案例的 40 次讀回共 2,304,000 bytes，4 個運算案例的 SSBO 讀回共 13,312 bytes，原生、MTK 錄製時讀回與兩向播放逐位元組一致。獨立測試均未加入全量。

416 項 Python 與 2 項 C++ 測試通過。原始批次和暫停記號備份在 `$WORK/resumed/gles31-binding-contradictory/original/`。原檢查點只重試第 20 筆，前 19 筆未變。13:34:23 歸檔暫停記號，四個工作從檢查點續跑。

Vulkan 原生新增 4 例 Fail。對 [dynamic_offset.two_pipelines 一組 12 例](reports/vk-dynamic-offset-native.json) 在 llvmpipe 各自啟動獨立行程，不載入錄放層。啟用與停用 Gallium 追蹤各跑一輪，都得到相同的 8 Pass、4 Fail。4 例均含 `pc_first` 且未使用 `single_layout`，輸出索引 4–7 或 8–11 預期依次為 100、200、300、400，實際全為 0。原生階段即可重現，尚未定位驅動或測試程式內部原因。保留原批次與 Fail，不進入交叉驗證。

### 2026-12-21 台灣時間 13:14，第 99 批 GLES 3.1 負向測試

12:40:51 第 31 筆 `dEQP-GLES31.functional.debug.negative_coverage.callbacks.buffer.framebuffer_texture_layer` 暫停。MTK 播放器拒絕了原廠錄檔中測試刻意引發的 GL 錯誤。[修正 02cedde](https://github.com/cclwylin/MTKCarbon/commit/02ceddeb456e0258bee12549c5acb533730a4663) 保留有號層級與層索引，重映射物件，核對 Mesa 的錯誤和失敗後的附件狀態，也涵蓋影像複製、多重採樣儲存與兩種 framebuffer invalidation。原廠錄製器在附件數量為 −1 時仍會讀取陣列而崩潰。測試代理只在該負數呼叫傳入空指標，保留目標、數量、矩形與 GL 錯誤。重試後前 30 筆未變，13:07:01 歸檔暫停記號並續跑。

13:07:05 第 36 筆 `dEQP-GLES31.functional.debug.negative_coverage.callbacks.texture.activetexture` 因播放器拒絕預期的 `GL_INVALID_ENUM` 再次暫停。[修正 529b698](https://github.com/cclwylin/MTKCarbon/commit/529b698198543ba1d7c6f3edcdb6a2c918e4f724) 核對貼圖單元與綁定、名稱數量、像素排列、mipmap、複製、一般與壓縮 2D 貼圖上傳。區分空指標及像素緩衝區位移，失敗的呼叫不更新追蹤狀態。重試後前 35 筆未變，13:12:51 歸檔記號並續跑。兩份原批次與記號分別保存在 `$WORK/resumed/gles31-framebuffer-layer/original/` 和 `$WORK/resumed/gles31-negative-texture/original/`。

[獨立驗證摘要](reports/gles31-framebuffer-texture-probes.json.gz) 涵蓋 callbacks、log、get_error 三種模式。15 例 framebuffer 共 231 筆、150 例貼圖共 1,239 筆預期錯誤，原生與兩種錄製的 QPA 通過，原廠錄檔在 MTK 播放時逐筆核對 Mesa。這些案例沒有影像可比，均為 `NoReference`。第 99、100 批實際經過其中 52 例。另以 15 例正向對照核對 103 個讀回區域，共 3,560,032 bytes，原生、MTK 錄製時讀回及兩向播放逐位元組相同。獨立測試均未計入全量。整合後 412 項 Python 與 2 項 C++ 測試通過。

### 2026-12-21 台灣時間 12:37，第 95 批分層繪製與 ASTC 立方貼圖

12:14:56 在 `dEQP-GLES31.functional.geometry_shading.layered.render_with_default_layer_2d_multisample_array` 暫停。MTK 播放原廠錄檔符合原生。原廠播放器在 MTK 錄檔第 10 次呼叫、原廠自播第 972 次呼叫都拒絕 `glTexStorage3DMultisampleOES`（`0x325`）。用 GLES 3.2 核心入口單獨錄製，確認原廠可播 `0x165`。[修正 899b972](https://github.com/cclwylin/MTKCarbon/commit/899b972dfd77642268924e230d3988bd807c97d7) 將兩種入口錄為等價核心指令，播放仍支援兩種格式。第 95 批重試第 24 筆，兩張 64×64 圖共 32,768 位元組均與原批的原生結果相符，前 23 筆不變。[24 例分層測試](reports/gles31-layered-msaa.json.gz) 共 96 次讀回、1,572,864 位元組，全量 24 例也已雙向通過。

另有 36 例 GLES 原生 `copy_image` 兩次因 SIGFPE 中斷。ASTC 12×10 立方貼圖邊長按區塊寬高公倍數向上取到 180，原本的 160×160 表面無法容納一格。首例 179×179 仍失敗，180×180 通過。[修正 f2c9a6b](https://github.com/cclwylin/MTKCarbon/commit/f2c9a6b797b710007435aaaf8fdbb15c098eb401) 僅將來源或目標為 ASTC 12×10 立方貼圖的 84 例調為 192×192，原生、觀測和兩套錄製共用設定。第 2300 至 2335 批逐例重試 36 例均 Pass，前 2,299 批雜湊及原有 78,788 筆 Pass 順序未變。單次直接繪製的 5 秒門檻維持原設定。

獨立交叉測試另發現 `texture2d_array_to_cubemap` 的壓縮貼圖上傳未錄製，播放也無法解析原廠的 `0x9b`。[修正 ec67ce7](https://github.com/cclwylin/MTKCarbon/commit/ec67ce75831f1641c7f677f9579d3bf503293710) 補齊 3D 壓縮貼圖及子區域上傳，分辨客戶端資料和解包緩衝區偏移。[36 例獨立驗證](reports/gles31-astc-cubes.json.gz) 在 16 例中逐筆核對 256 次上傳共 1,615,872 位元組。36 例共 1,888 次讀回、174,075,984 位元組，MTK 即時、MTK 自播和兩向交叉全都符合原生。正式快照時這 36 例仍待全量交叉檢查。所有獨立重測均未加到全量。

整合遠端 Aztec 更新後，376 項 Python 及 2 項 C++ 測試通過。原交叉批次與暫停記號保存在 `$WORK/resumed/gles31-layered-msaa/original/`，原生中斷批次副本在 `$WORK/resumed/gles31-native24/original/`。12:36:29 歸檔暫停記號並從檢查點恢復四個工作。

### 2026-12-21 台灣時間 12:06，第 88 批 GLES 3.1 間接繪製與壓縮影像測試

11:41:53 在 `dEQP-GLES31.functional.draw_indirect.instancing.draw_arrays_indirect_grid_100x100` 暫停。兩套錄檔的命令都要求繪製 10,000 個實例，每個實例 6 個頂點。MTK 播放器拒絕超過 4,096 個實例的命令。擴測另發現 7 例由運算著色器寫入索引，主機端沒有可用的最新副本。[修正 19fc5e7](https://github.com/cclwylin/MTKCarbon/commit/19fc5e7279583a15be3de9fb8cc2f0d42d3eec8c) 沿用直接繪製的 1,600 萬頂點總量及逐屬性邊界檢查，在同步後驗證並讀取 GPU 上的命令與索引範圍。

[間接繪製獨立驗證](reports/gles31-indirect-draw.json.gz) 共 28 例。兩套錄檔的 234 筆命令與實際索引一致。28 次讀回共 1,612,800 位元組，MTK 即時、MTK 自播及雙向交叉均與原生逐位元組相同。第 88 批首例重試的兩向雜湊均符合原批 57,600 位元組的原生結果。正式快照已有 25 例由全量排程驗證。原批與暫停記號保存在 `$WORK/resumed/gles31-indirect-grid/original/`。

GLES 原生第 1989、2017 批的 `copy_image.compressed.viewclass_eac_r11.r11_eac_r11_eac.texture2d_to_texture2d` 兩次達到程序時限。dEQP 驗證 132×124 來源影像時，160×90 的 pbuffer 高度不足。開關 Gallium 追蹤都能重現。高度 123 仍停滯，124 已通過。[修正 7379ae9](https://github.com/cclwylin/MTKCarbon/commit/7379ae9311a346ac6b2f56ff905dc2114d51bdd7) 僅讓 GLES 3.1 `copy_image.compressed` 與 `copy_image.mixed` 的全量原生、觀測及兩套錄製使用 160×160。其他測項維持原尺寸，單次直接繪製的 5 秒規則未變。

前 2,017 批檔案雜湊和原有 73,989 筆 Pass 順序未變。第 2018 批重試首例通過，第 2019 批完成其餘 36 例，均為原生 Pass。[兩組首例獨立驗證](reports/gles31-copy-surface.json.gz) 的 32 次讀回共 1,571,184 位元組，原生、MTK 即時、自播和兩向交叉均相同。兩組獨立重測都未加到全量。323 項 Python 及 2 項 C++ 測試通過，12:05:21 歸檔暫停記號並恢復四個工作。

第 1909 批的 `dEQP-GLES31.functional.shaders.framebuffer_fetch.basic.last_frag_data` 單獨執行原生測試仍出現 64×64 影像比對失敗，保留原生 Fail，未送入交叉檢查。

### 2026-12-21 台灣時間 11:34，第 77 批 GLES3 緊密封裝的頂點屬性

11:10:23 在 `dEQP-GLES3.functional.vertex_arrays.single_attribute.strides.int2_10_10_10.user_ptr_stride16_components4_quads1` 暫停。單例重現時，MTK 播放原廠錄檔符合原生，MTK 錄製器卻因無法辨識有號的 `GL_INT_2_10_10_10_REV` 而拒絕寫出繪製資料。[修正 58f96a5](https://github.com/cclwylin/MTKCarbon/commit/58f96a5267b37de14331904ad601b850ed668582) 讓錄製器依應用程式的步幅讀取有號、無號兩種格式，每個頂點的四個分量合佔 4 位元組。播放前也會檢查分量數，並拒絕在 `glVertexAttribIPointer` 使用這兩種格式。

[獨立驗證](reports/gles3-packed-attrib.json.gz) 涵蓋 42 例，包含 17 位元組的非對齊步幅、非零起點與偏移。每例原生與兩套錄製 QPA 均為 Pass。兩套錄檔實際使用的 32,358 個頂點資料一致。42 次讀回共 2,419,200 位元組，MTK 即時、MTK 自播及雙向交叉均與原生逐位元組相同。319 項 Python 測試與兩項 C++ 測試通過。

原批次與暫停記號保存在 `$WORK/resumed/gles3-packed-attrib/original/`。只重試第 51 筆，兩向各 57,600 位元組符合原生，前 50 筆未變。11:32:35 歸檔暫停記號並從檢查點恢復四個工作。正式快照時全量已跑到這組的 2 例，均為雙向相同。獨立重測未計入全量。

### 2026-12-21 台灣時間 11:08，第 74 批整數紋理與原生單例重試

10:45:21 在 `dEQP-GLES3.functional.texture.format.sized.2d.rgb32i_pot` 暫停。原廠錄檔交給 MTK 播放時符合原生，MTK 錄製器則因缺少 `GL_RGB_INTEGER` 的傳輸大小而拒絕寫檔。[修正 784a6fb](https://github.com/cclwylin/MTKCarbon/commit/784a6fbbe1f909da3048c3146e4c7a9c7b65ecfe) 補齊 RG、RGB 整數紋理及每個像素佔 4 位元組的 RGB10_A2UI。首例原始範圍為 (8, 0, 128, 90)，兩向的 46,080 位元組都與原生相同。第 74 批只重試第 32 列，前 31 列未變。11:07:18 歸檔暫停記號並恢復四個工作。

[獨立驗證](reports/gles3-integer-textures.json.gz) 涵蓋 102 例 2D、立方體、陣列及 3D 紋理，三份 QPA 均為 Pass。逐筆核對 674 對上傳指令的參數、長度與資料雜湊。674 次讀回共 6,464,936 位元組，原生、MTK 即時、兩向交叉與 MTK 自播全部一致。正式快照時其中 12 例已在全量通過，其他案例依原清單排程。所有獨立重測均未加入全量。

**GLES 原生記憶體錯誤**　原生第 1733 批的 `texture.units.all_units.only_cube.8` 在 1.5 GiB 位址空間限制下出現 `ResourceError`。相同限制下獨立重測通過。原生工作現在遇到首次資源錯誤會在新程序重試一次，若再次失敗仍保留錯誤。第 1778 批單例正式重試通過，前 1,777 份批次的雜湊未變，Pass 清單只新增此例。另做交叉測試時，原廠錄製碰到 768 MiB 常駐記憶體限制，MTK 暫存事件檔超過 32 MiB。僅調整 GLES3 `texture.units` 錄製額度，原廠常駐記憶體與工作目錄分別為 1,536 和 384 MiB，MTK 單檔為 128 MiB。重測核對 1,620 對紋理上傳及 46,080 位元組讀回，兩向皆相同。原生和播放限制未變。

**Vulkan**　新增 10 例 opaque FD 的原廠單例自播都在 `vkGetMemoryFdKHR` 回報未實作。原廠錄製交給 MTK 播放的 24 次讀回與原生相同，這 10 例僅列單向。新增的 26 例原生 Fail 集中在 `robust.null_descriptor_size`，傳統與稀疏緩衝區各 13 例。停用錄放層逐例重跑，均重現預期 1、實際 0，未送交叉測試。新增 1 例 `SlowTimeout`，`graphics_geom_buffers8_sets1` 第 2,117 次 Mesa 直接繪製耗時 5,000,506,118 ns。單次逾 5 秒才略過的規則未變。

`make -j3 gles test` 通過 317 項 Python 與 2 項 C++ 測試。原始交叉批次、原生批次備份和已歸檔記號分別存於 `$WORK/resumed/gles3-texture-rgb32i` 下的 `original/`、`native-original/` 和 `resolved.json`。

### 2026-12-21 台灣時間 10:36，第 63 批 BaseVertex 修復與續跑

10:12:17 在 `dEQP-GLES31.functional.draw_base_vertex.draw_elements_base_vertex.builtin_variable.vertex_id` 暫停。原廠錄檔交給 MTK 播放的兩張 64 × 64 圖都符合原生。MTK 錄製器拒絕了第一次繪製的 6 個主機端 16 位元索引，第二次繪製則使用索引緩衝區。兩次的頂點屬性都在緩衝區內，基底皆為 4。

[修正 45b6b95](https://github.com/cclwylin/MTKCarbon/commit/45b6b950b97b8ab55625adec3b35391786825cbb) 分開處理索引來源和頂點屬性來源，補上範圍與實例化繪製。播放器支援核心、EXT 和 OES 三種入口。先檢查原始索引的宣告範圍，再套用有號基底檢查頂點緩衝區界線。非零基底搭配主機端頂點屬性的錄製仍會拒絕，避免讀取未調整的指標。原廠對自己的 OES 實例化錄檔回報 `Unrecognised tag (Id: 0)`，因此 MTK 將實例化呼叫寫成相同參數的核心指令 `0x146`。其餘兩種仍使用原廠可播放的 OES 指令。

[獨立重測 114 例](reports/gles31-draw-base-vertex.json.gz) 分為一般、範圍、實例化各 38 例。三份 QPA 均為 Pass，兩種錄檔的 333 對 BaseVertex 繪製參數和索引資料逐筆相同。333 次讀回共 18,933,504 位元組，原生、MTK 即時、兩向交叉和 MTK 自播全部一致。另用 6 份原廠錄檔驗證三種入口與兩種索引來源，18 次單像素讀回皆正確。`make -j3 gles test` 通過 313 項 Python 測試和 2 項 C++ 測試。獨立結果均未加入全量統計。

原批與當時的暫停記號保存在 `$WORK/resumed/gles31-draw-base-vertex/original/`。以 `--retry-only` 重試第 52 列，核對原生與兩向雜湊一致、前 51 列不變後，歸檔記號至 `resolved.json`。10:36:25 四個工作從檢查點續跑。維持 Mesa 單次直接繪製逾 5 秒記為 `SlowTimeout` 的規則。

10:37:34 快照時，全量批次已完成這組中的 64 例，兩向都與原生相同，且原生讀回雜湊和獨立重測一致。其餘 50 例依原生 Pass 清單順序等待全量交叉檢查。

### 2026-12-21 台灣時間 10:11，第 61、62 批修復與續跑

**第 61 批 Android Extension Pack**　09:29:39 在 `extensions.ext_draw_buffers_indexed` 暫停。交叉環境隱藏了案例要查的 `GL_EXT_draw_buffers_indexed`，原生觀測和兩個錄製程序都回報缺少必要擴充。[修正 ba201d9](https://github.com/cclwylin/MTKCarbon/commit/ba201d9b6c965521012905ae5a5cfe65e19840c4) 讓這組保留 Mesa 原生擴充。[獨立重測 56 例](reports/gles31-android-pack.json.gz) 的三份 QPA 均為 Pass。16 例共 737,280 位元組的兩向讀回逐位元組等於原生。首例和另外 39 例無讀回。原批只重試首個異常列，前 42 列未變，10:02:29 續跑。

**第 62 批影像複製**　10:03:00 在 `copy_image.non_compressed.viewclass_128_bits.rgba32f_rgba32f.texture2d_to_texture2d` 暫停。隱藏擴充使 GLSL ES 降至 3.10，無法編譯 3.20 著色器。保留原生能力後，發現 MTK 播放器不認得原廠的 `0x18c`，錄製端也漏記影像複製。原廠自播在第 1,826 個呼叫回報 `glCopyImageSubDataEXT` 未實作。

[修正 4ff7540](https://github.com/cclwylin/MTKCarbon/commit/4ff75408e49f2e52ed9476469615588e146b3244) 讓 MTK 播放器識別核心、EXT、OES 三種指令，分別對應材質與渲染緩衝區的物件名稱。錄製端轉呼叫應用程式要求的入口，將相同參數寫成原廠可播放的核心指令 `0x140`。另補上只有清色與複製時的整數讀回設定。混合 RGBA8 和整數的案例只在原廠播放時沿用原生 RGBA8 設定，避免 Mesa 選到 RGB10_A2。未忽略播放錯誤或轉換讀回值。

[獨立重測 30 例](reports/gles31-copy-image.json.gz) 覆蓋 32 至 128 位元格式、2D、3D、立方體、陣列和渲染緩衝區。核對兩種錄檔共 578 對複製指令，15 個參數與錯誤欄位逐筆相同。424 次讀回共 15,733,760 位元組，原生、MTK 即時、兩向交叉與 MTK 自播全部相同。首例 8 次讀回共 289,760 位元組，原批重試也通過，前 20 列未變，10:10:27 續跑。另以原廠獨立錄檔驗證三種入口各自的 8 位元組讀回。最終 `make -j3 gles test` 通過 311 項 Python 測試及 2 項 C++ 測試。

兩次都在保留原批並以 `--retry-only` 驗證後才歸檔暫停記號。工作區的 `$WORK/resumed/gles31-android-pack` 及 `$WORK/resumed/gles31-copy-image` 各保留 `original/` 和 `resolved.json`。獨立測試均未加入全量。維持 Mesa 單次直接繪製逾 5 秒才記為 `SlowTimeout` 的門檻。

### 2026-12-21 台灣時間 09:28，正式快照後的第 60 批修復

09:26 快照後，`primitive_bounding_box.state_query.getinteger64` 因缺少 `GL_PRIMITIVE_BOUNDING_BOX` 的八分量定義暫停。保留 `$WORK/resumed/gles31-primitive-bound/original`，核對原檔 15 次查詢的全部 64 位元分量。將記憶體副本的第八個分量更動一個位元，播放器如期拒絕。重試保留前 62 列，原例只列無讀回，09:28 歸檔記號後四個工作恢復。

獨立驗證 5 例狀態查詢無讀回，另 4 例繪圖共 48 張的兩向讀回與原生相同。原廠自播仍在 `glPrimitiveBoundingBoxEXT` 回報未實作。嘗試將該呼叫寫入 MTK 錄檔也觸發相同錯誤，已撤回這項實驗，維持既有錄製行為。這 4 例僅證明 Mesa 影像一致，MTK 錄至原廠播未驗證邊界框指令本身。最終 307 項 Python 測試及兩個 C++ 程式通過。

### 2026-12-21 台灣時間 09:09 起，第 57 至 59 批修復與續跑

以下獨立重測均未加到全量。每次只用 `--retry-only` 重試原批的異常列，核對原有前綴完全相同後才歸檔暫停記號。五份原批與對應記號保存在 `$WORK/resumed` 下的 `gles-debug-flush-map`、`gles-fbo-cubearray`、`gles-fbo-noattach`、`gles31-resource-name`、`gles31-layout-binding` 目錄。上方機器快照的增量以上一份正式報告 08:15:57 為準。相較 08:49:58 的對話回報，原生已查 +2,625、交叉已查 +286、雙向相同 +193。

- **第 57 批第 54 列，09:09 恢復。** [32404b8](https://github.com/cclwylin/MTKCarbon/commit/32404b8f014cab326bcd7f5aee72c96cbef50746) 處理失敗的映射、解除映射、讀取與物件操作。PVRCarbon 2026 R2 遇到故意傳入的 flush 長度 `-1`，寫出宣告長度不符的資料段。完整 bundle 仍會被拒絕。僅在三種明確的負向 flush 測試以 `PVRCARBON_bundle_parts=false` 錄製，驗證原始呼叫段的 19 筆緩衝區指令和 9 次預期錯誤。沒有開啟無效的資料段。Mesa 日誌證明原廠額外查詢兩次緩衝區，已核對 log 模式的訊息數量及內容。原例列無讀回，MTK 未產生可供原廠播放的影格。[33 例獨立核對](reports/gles31-debug-flush.json)均無讀回。
- **第 57 批第 59 列，09:13 恢復。** [a18c874](https://github.com/cclwylin/MTKCarbon/commit/a18c874c3642e7d6cfa2fbe3a4f0470ddcc5f887) 保留立方體陣列測試要求的 GLSL ES 3.20。原例 `texcubearray.rgba32i` 的 128×90 讀回共 46,080 bytes，交叉兩向及即時錄製均符合原生。另補上 RGBA16 每像素 8 bytes 的錄製、播放與獨立觀測。[36 個立方體陣列格式和 3 個 16 位元紋理格式](reports/gles31-fbo-color.json.gz)合計 1,935,360 bytes，含 MTK 自播均相同。
- **第 58 批第 34 列，09:16 恢復。** [8c3edb2](https://github.com/cclwylin/MTKCarbon/commit/8c3edb2763cf206e8b38d57c50eb73875aca9bbd) 允許無附件 framebuffer 設定預設寬、高與取樣數。[73 例無附件測試](reports/gles31-no-attachments.json.gz)核對 288 筆遮蔽查詢及 212 筆 framebuffer 狀態，均無讀回。另以記憶體副本更動一個查詢值和一個狀態值，播放器都能拒絕。
- [277167c](https://github.com/cclwylin/MTKCarbon/commit/277167cda8c27fe150c9ed6eaa2a7ea982cbec54) 驗證附件設定、配置及 blit 失敗時的驅動錯誤，保留應用程式的除錯過濾設定。18 例負向測試無讀回。2 例 GLES2 正常繪圖雙向與自播均相同。[8f42f45](https://github.com/cclwylin/MTKCarbon/commit/8f42f4580b03ee526df169af0543524d68f1771f) 補記首次繪製前已上傳紋理的讀回以及 sRGB 開關。獨立測試 `framebuffer_srgb_enabled_blend` 原本第 4、8、12、16、20 張各差 34,560 bytes。修正後 [4 例共 290 張](reports/gles31-srgb-control.json.gz)的 19,005,440 bytes 逐一符合原生、兩向和 MTK 自播。
- **第 58 批第 59 列，09:22 恢復。** [7a9156d](https://github.com/cclwylin/MTKCarbon/commit/7a9156d01044d661261a00d3cabee82ad3b2b5d1) 修正 `program_interface_query` 的 GLSL ES 3.20 環境並核對資源名稱、索引、位置、查詢長度與實際寫回的參數。原例 `buffer_limited_query.resource_name_query` 和獨立 72 例均無影像。
- [5faa25e](https://github.com/cclwylin/MTKCarbon/commit/5faa25e0dd25c4f0d7c3321987c4f8b6790ebe3f) 與 [97a8957](https://github.com/cclwylin/MTKCarbon/commit/97a8957105760d45c9017fdfa87f38e37619ad06) 修正失敗的 RGBA16 單像素讀回與繪製前的讀取附件選擇。首次自播發現漏記 `GL_NONE` 和未掛載的讀取槽位，補錄後 [11 個控制測試](reports/gles31-resource-controls.json.gz)的 8 個預期錯誤未產生像素，3 個有效讀回合計 24 bytes 與 Mesa 事件自播一致。
- **第 59 批第 62 列，09:25 恢復。** [42306f6](https://github.com/cclwylin/MTKCarbon/commit/42306f6727f6ab501c03952fe43a36bafd557ceb) 修正 `sampler2d.vertex_binding_array`。原廠只保存陣列第一個元素的查詢值，後六個長度為零。已核對第一個綁定值 125、作用中陣列型別與長度，並在 Mesa 逐項驗證 125 至 131。原始錄檔及重試七張影像皆符合原生，原批前 61 列不變。[獨立 60 例](reports/gles31-layout-binding.json.gz)共 272 張影像、15,667,200 bytes，逐一核對原生、兩向、即時錄製與 MTK 自播。最終 `make test` 通過 307 項 Python 測試與兩個 C++ 程式。

### 2026-12-21 08:49:58 台灣時間，GLES 第 57 批仍暫停

08:47 續跑後，`debug.negative_coverage.callbacks.buffer.flush_mapped_buffer_range` 出現錄放錯誤。保留 `$WORK/repair-request.json`、原批 54 列和 `$WORK/resumed/gles-debug-flush-map/original`。四個工作均已退出，沒有鎖占用，階段為 `repair`。目前原生已查 385,259，交叉已查 58,429，雙向相同 53,717。相較上方正式快照分別增加 3,096、405、345 例，留待下次正式報告統計。

- 原生單例與原廠錄製時的 dEQP 都通過。PVRCarbon 2026 R2 產出的外部資料段宣告長度超出實際資料，MTK 讀入時回報 `truncated external write`。未變更長度檢查，未將不完整資料送交播放器。原廠錄檔只保留於工作區，未提交。
- [MTK 端修正 237ca97](https://github.com/cclwylin/MTKCarbon/commit/237ca976287e4752af2ea3e46b12b990568d2fcf) 保留預期失敗的顯式 flush 指令及帶正負號的參數，不把失敗長度當作上傳位元組數。單獨重跑 MTK 錄製時應用程式通過，從產生緩衝區到刪除共 19 筆指令在新 Mesa pbuffer 驗證，9 次預期驅動錯誤均符合。[獨立驗證](reports/gles31-debug-flush.json)沒有影像讀回，不算雙向或單向。合併後 `make test` 通過 270 項 Python 測試和兩個 C++ 測試程式。
- 原廠錄至 MTK 播仍缺少可完整解析的錄檔。下一輪先確認原廠對這項負向測試的錄製支援。未解決前保留暫停記號，不覆寫原批，不新增例外。

### 2026-12-21 08:00 台灣時間的回歸修正

- **07:58 暫停，08:04 恢復。** GLES 第 51 批首個異常為 `geometry_shading.query.geometry_linked_vertices_out`。原廠錄檔在 `glGetProgramiv` 回報預期的 `GL_INVALID_OPERATION` 時沒有輸出陣列。MTK 把錯誤碼與下一筆指令誤讀成長度。[修正 de11d65](https://github.com/cclwylin/MTKCarbon/commit/de11d657a5017f3ce25e87267d6c25d92727a4f8) 核對幾何程式查詢值、驅動錯誤和後續的 `glGetError` 指令，也補齊 framebuffer 分層與多重取樣配置。原例重試保留 `NoReference`。延伸測試確認 sample shading 需要 GLSL ES 3.20，交叉環境保留該組的原生擴充，錄製端補記啟用狀態、最小取樣率與多重取樣紋理儲存。[47 例獨立對照](reports/gles31-geometry-sampling.json.gz)含 39 例無讀回與 8 例繪圖。修正前被拒絕的 7 份幾何查詢錄檔均已完整播放，繪圖 40 張影像共 2,621,440 bytes，兩向與 MTK 自播均符合原生。
- **08:05 暫停，08:07 恢復。** GLES 第 52 批 `vertex_attribute_binding.usage.single_binding.elements_1` 原廠錄至 MTK 播遇到未支援的 `0xF9`，反向因 MTK 漏錄頂點綁定而畫面不同。[修正 278685b](https://github.com/cclwylin/MTKCarbon/commit/278685be9d7e9625a775241c9d8a716981d665df) 補齊 5 種指令，按實際 VAO 的步長、實例除數、綁定與相對位移檢查緩衝區範圍。原例重試兩向符合暫停前的 64×64 原生影像。[31 例獨立對照](reports/gles31-vertex-binding.json.gz)中 19 例兩向各 311,296 bytes 均符合原生，兩個播放器對 MTK 錄檔的整張交換畫面也一致。12 例錯誤參數測試已核對預期的驅動錯誤，沒有讀回。
- **08:07 暫停，08:11 恢復。** GLES 第 52 批 `program_uniform.by_pointer.get_uniform.basic.float_vertex` 遇到未實作的 `0x112`。原例只查詢 uniform，沒有可比影像，重試保留 `NoReference`。[修正 510a8a2](https://github.com/cclwylin/MTKCarbon/commit/510a8a2a32058bceb92bd794ca89138e0d928ba2) 支援 33 種 `glProgramUniform*` 指令與無號查詢，按指定的程式與位置寫入。原廠部分陣列查詢只記錄第 0 個元素，其他元素長度為零。對這些查詢須核對陣列名稱、有效範圍、位置和先前的寫入，再比對驅動的實際輸出。[154 例獨立對照](reports/gles31-program-uniform.json.gz)核對 183 筆這類元素。43 例繪圖兩向各 176,128 bytes，MTK 自播也與原生一致，另 111 例無讀回。
- **08:12 暫停，08:14 恢復。** GLES 第 53 批 `blend_equation_advanced.state_query.blend_advanced_coherent_getinteger64` 遇到不支援的 `0x9285`。[修正 edb0183](https://github.com/cclwylin/MTKCarbon/commit/edb01830d3ce68d73ce7d9e6487cbd0db2925aab) 補上 64 位元狀態和布林、32 位元、64 位元索引查詢，檢查繪製緩衝區編號與回傳寬度。保留原生擴充，避免索引查詢回報 `GL_INVALID_ENUM` 和 GLSL ES 3.20 編譯失敗。原例為無讀回。[32 例獨立對照](reports/gles31-advanced-blend.json.gz)有 12 例無讀回、20 例繪圖，100 張影像兩向各 4,899,840 bytes，MTK 自播也與原生一致。

GLES 原生第 1346 批的 `local_variable_hides_function_parameter_vertex` 與 `_fragment` 均在不載入錄製器的單例重測中重現編譯失敗。Mesa 回報區域變數 `x` 重複宣告，兩例保留原生 Fail，未送交叉測試。QPA 在 `$WORK/resumed/gles2-scoping-1346`。

本輪的原批次、單例和暫停記號保存在 `$WORK/resumed/` 的 `gles-geometry-query`、`gles-vertex-binding`、`gles-program-uniform`、`gles-blend-coherent`。已逐批確認只替換異常列。獨立對照不加入全量，無讀回與計時案例不算雙向成功。維持 Mesa 單次直接繪製逾 5 秒的 `SlowTimeout` 規則。`make test` 通過 209 項 Python 測試及兩個 C++ 測試程式。

### 08:15:57 正式快照後的修正

- **08:16 暫停，08:20 恢復。** GLES 第 54 批 `separate_shader.pipeline.different_constant_separate_programs` 原廠錄檔的 `glUseProgramStages`（`0x134`）未被辨識，MTK 漏錄管線操作，反向也出現畫面差異。[修正 c890ab8](https://github.com/cclwylin/MTKCarbon/commit/c890ab851a3aff0d26c0b419edd675c6f53d911b) 支援分離式程式建立、階段綁定、驗證及作用中程式。無效管線的繪製須同時符合驗證失敗與驅動的 `GL_INVALID_OPERATION`。原例重試的 8 張影像共 368,640 bytes，兩向都與暫停前的原生結果一致。原始批次與記號在 `$WORK/resumed/gles-separate-shader`。
- 獨立測試 `api.active_program_uniform` 時，PVRCarbon 2026 R2 播放原廠與初版 MTK 錄檔均出現 `SIGSEGV`。只有管線提供作用中程式時，MTK 把 `glUniform1f` 寫入錄為指向該程式的 `glProgramUniform1f`，原廠播放器便能完成。未新增單向例外。[41 例獨立對照](reports/gles31-separate-shader.json.gz)有 37 例繪圖共 285 張影像，兩向各 13,132,800 bytes 與原生相同，兩個播放器的完整交換畫面也一致。4 例無讀回。最終 `make test` 通過 212 項 Python 測試與兩個 C++ 測試程式。快照後的全量增量留至下次報告，獨立對照不計入全量。
- **08:20 暫停，08:23:54 恢復。** Vulkan 的 `00174552` 批次共 55 例，174741、174743、174746 僅 MTK 錄至原廠播的結果不同，首例是 `use_after_copy.r32g32b32_sfloat.general.32x32x2_regions_3d_img_3d_view_linear`。三例單跑通過。重跑末 15 例 8 輪，有 1 輪重現完全相同的三個差異雜湊。第二與第三次提交間，MTK 將 GPU 正在寫入的線性影像誤記為兩段各 8,192 bytes 的主機上傳，重播結果受執行時序影響。[修正 09c73f6](https://github.com/cclwylin/MTKCarbon/commit/09c73f65b205f20d13a829492c9625ad6a07e04f) 只在 `core.use_after_copy` 測項啟用 `MTK_FULL_DEVICE_LINEAR_COPIES=1`。僅對初始布局為 UNDEFINED、整塊獨用且無別名的線性傳輸目的影像略過自動取樣，保留顯式 flush 與一般主機寫入追蹤。[獨立重測](reports/vk-linear-copy.json.gz)中末 15 例連續 12 輪及全批 55 例均通過，後者每向 1,409,024 bytes（不含長度欄位），MTK 自播也與原生相同。全量只重試 3 例，兩向皆符合原生，其餘 52 例原樣保留。原始批次及暫停記號在 `$WORK/resumed/vk-linear-sfloat`。`make test` 通過 212 項 Python 測試與兩個 C++ 測試程式。獨立對照未加入全量。
- **08:25 暫停，08:28 恢復。** GLES 第 56 批 `tessellation_geometry_interaction.render.scatter.geometry_scatter_layers` 在交叉環境被限制到 GLSL ES 3.10，需 3.20 的五個著色器編譯失敗。單例恢復原生擴充後，MTK 又以 160×90 的視窗尺寸檢查 256×256 陣列紋理層的讀回，且未錄下分層繪製的 `glFramebufferTexture`。[修正 7af783e](https://github.com/cclwylin/MTKCarbon/commit/7af783e6b14510448726551cc344ec4f7073a84b) 保留該組的原生擴充、補錄分層綁定，並在錄放兩端按紋理的 mip 層級追蹤實際尺寸。全量只重試這例，8 層共 2,097,152 bytes，原生、兩向與 MTK 自播相同，其餘 46 例原樣保留。原始批次與暫停記號在 `$WORK/resumed/gles-scatter`。[12 例獨立對照](reports/gles31-layered-scatter.json.gz)有 11 例繪圖共 18 張影像，兩向各 2,138,112 bytes 均符合原生，另 1 例無可比讀回，均未加入全量。`make test` 通過 213 項 Python 測試及兩個 C++ 測試程式。
- **08:29 暫停，08:34 恢復。** GLES 第 57 批 `debug.state_query.debug_group_stack_depth_getboolean` 遇到未實作的 `glPushDebugGroup`（`0x247`）。[修正 f238753](https://github.com/cclwylin/MTKCarbon/commit/f238753a37cb6588a113cfe7abe784826dad0ac3) 核對進出群組的堆疊深度及回呼指標身分，使用本機回呼，不執行錄檔中的位址。延伸測試逐項比對 Mesa 實際回報的預期錯誤。`buffer.read_pixels` 的 5 次呼叫均失敗，舊觀測器曾把未寫入的 4 bytes 當成影像。`buffer_sub_data` 只為觸發錯誤而映射未初始化的緩衝區，5 bytes 另比對原生觀測、MTK 錄製時及原廠錄至 MTK 播的值，未當作繪圖輸出。原例只替換 1 列，其餘 28 列未變。原例及[14 例獨立對照](reports/gles31-debug-state.json.gz)均無可比讀回，不計為雙向相同。原始批次、單例及暫停記號在 `$WORK/resumed/gles-debug-state`。`make test` 通過 222 項 Python 測試與兩個 C++ 測試程式。
- **08:34 暫停，08:38 恢復。** GLES 第 57 批續跑時，`debug.negative_coverage.callbacks.buffer.readn_pixels` 遇到未實作的 `glReadnPixels`（`0x24D`）。[修正 7a2c368](https://github.com/cclwylin/MTKCarbon/commit/7a2c3687d3e4ab9080198ef3f5f8e680e6c34cdc) 逐次核對 7 個預期錯誤，包含目的緩衝區只有 4 bytes 的尺寸檢查。原例保留無讀回，批次另 42 例未變。延伸修正按實際 FBO 類型、取樣及格式排除失敗讀取，並核對索引緩衝區綁定錯誤。[6 例獨立測試](reports/gles31-debug-readn.json.gz)核對 41 次預期錯誤，其中 5 例沒有讀回。`read_pixels_format_mismatch` 有 6 次失敗及 2 次成功的 1×1 直接讀取，依序為 RGBA8、BGRA8。兩向及 MTK 自播的 8 bytes、格式與範圍均符合原生。這例測的是格式，沒有繪製場景。獨立測試未加入全量。原始批次、單例及暫停記號在 `$WORK/resumed/gles-debug-readn`。`make test` 通過 227 項 Python 測試及兩個 C++ 測試程式。
- **08:38 暫停，08:40 恢復。** GLES 第 57 批 `debug.negative_coverage.callbacks.buffer.clear_bufferiv` 以無效目標或超出範圍的索引測試驅動錯誤。MTK 播放時沒有核對原廠記錄的預期錯誤，錄製端也會拒絕這些呼叫。[修正 0901844](https://github.com/cclwylin/MTKCarbon/commit/0901844fb940d41b11832e6bbe586bff4a13aa76) 檢查四種 `glClearBuffer*` 的參數、實際繪製緩衝區上限、原廠記錄和 Mesa 錯誤碼。無效呼叫不讀取用戶端數值，也不當作顏色寫入。[4 例獨立重測](reports/gles31-debug-clear.json.gz)共核對 27 次預期錯誤。4 例均無影像讀回，不計為雙向成功。全量只重試首例，保留無讀回分類和其餘 47 列。原始批次、單例及暫停記號在 `$WORK/resumed/gles-debug-clear`。`make test` 通過 229 項 Python 測試及兩個 C++ 測試程式。
- **08:40 暫停，08:42 恢復。** GLES 第 57 批 `debug.negative_coverage.callbacks.buffer.copy_buffer_sub_data` 的 `glCopyBufferSubData`（`0x9D`）未被辨識。[修正 f9d5a92](https://github.com/cclwylin/MTKCarbon/commit/f9d5a9203eb6c703664e50856c92e187d97878e0) 按緩衝區大小、綁定、重疊與映射狀態檢查每次複製。在實際映射期間核對驅動拒絕複製的錯誤。共核對 15 次預期錯誤，兩次映射合計 8 bytes，原生、MTK 錄製時及原廠錄至 MTK 播均相同。這些控制資料不算繪圖讀回，原例重試保留無讀回分類，另 51 列原樣保留。原始批次和暫停記號在 `$WORK/resumed/gles-debug-copy`。`make test` 通過 231 項 Python 測試與兩個 C++ 測試程式。

Vulkan 原生 `binding_model` 第 00006175、00006207 批新增 13 例 `null_descriptor_size.*_storage_texel_buffer` 失敗。移除所有錄製層和預載後，首例 6209 的 `compute_comp_storage_texel_buffer` 仍在 set 0、binding 0 得到 0，預期為 1。13 例保留原生 Fail，不送交叉。單例 QPA 在 `$WORK/resumed/vk-binding-6207`。[原生失敗明細與 GLES 映射對照](reports/gles31-debug-copy-vk-binding.json.gz)的獨立重測未加進全量。
- **08:42 暫停，08:47 恢復。** GLES 第 57 批 `debug.negative_coverage.callbacks.buffer.draw_buffers` 原生通過，PVRCarbon 2026 R2 錄製在 `glDrawBuffers(-1, …)` 收到 SIGSEGV。原始批次、單例、恢復 Mesa 擴充及原廠 API 驗證都重現，原始失敗保存在 `$WORK/resumed/gles-debug-drawbuffers`。[修正 dc63a6a](https://github.com/cclwylin/MTKCarbon/commit/dc63a6ae1ee450b2fd131510fc776a7382b56ef7) 限定在 GLES31 debug 負向測試的 `buffer.draw_buffers`，只在原廠錄製時把負數筆數對應的無效陣列指標設為 NULL。保留筆數 -1、原始呼叫順序及 GL_INVALID_VALUE。MTK 不讀取無效陣列，播放端核對實際錯誤和除錯訊息。[3 例獨立對照](reports/gles31-debug-draw-buffers.json.gz)含 callbacks、get_error、log，各 9 次呼叫，逐行核對原生觀測、MTK 及原廠錄製 QPA 的呼叫和驅動訊息。3 例均無讀回，不加進雙向成功。全量只重試首例，保留無讀回及其餘 52 列，未新增單向例外。已合併遠端 `444ea75` 的錄檔裁切功能，重新建置後 `make test` 通過 268 項 Python 測試和兩個 C++ 測試程式。

### 2026-12-21 07:30 台灣時間的回歸修正

- **07:20 暫停，07:32 恢復。** 第 48 批的 `dEQP-GLES31.functional.stencil_texturing.format.depth32f_stencil8_2d_array` 原生通過。MTK 播放器不認得原廠的 `0x21f`，錄製器又漏記 `glTexStorage3DEXT`，導致原廠播放時 `glTexSubImage3D` 回報 `GL_INVALID_OPERATION`。[修正 242d545](https://github.com/cclwylin/MTKCarbon/commit/242d54555fecd777342d4026dc21f6f36fae2390) 補齊錄放指令和單位元組模板上傳。原例重試的 7 層共 59,696 bytes，兩向都與暫停前的原生讀回一致。[模板紋理 14 例](reports/gles31-stencil-texturing.json.gz)逐例符合全量結果，32 次讀回每方向 2,282,368 bytes，MTK 自播也一致。修正前失敗的 5 份原廠錄檔都已成功重播。
- **07:34 暫停，07:37 恢復。** 第 49 批的 `state_query.boolean.sample_mask_getinteger64` 因播放器不支援 `GL_SAMPLE_MASK` 查詢而中斷。[修正 12a207b](https://github.com/cclwylin/MTKCarbon/commit/12a207bace6b96c91061d31914a2f0a1813e6004) 新增 56 種純量狀態與 10 種綁定查詢，驗證 64 位元結果，並處理程式管線的建立、綁定、刪除和編號重用。[111 例獨立對照](reports/gles31-state64.json.gz)原有 66 例被拒絕，修正後兩輪各 140 次查詢均符合驅動值。原例重試與獨立測項都沒有影像或緩衝區讀回，保留 `NoReference`。
- **07:38 暫停，07:42 恢復。** Vulkan 的 `00173272` 批次在 `resolve_image.copy_with_regions_before_resolving.4_bit` 遇到原廠指令 `0x0400007a`。舊 MTK 錄檔漏記核心 `vkCmdResolveImage`，但反向讀回仍能碰巧相同。[修正 cc52ac0](https://github.com/cclwylin/MTKCarbon/commit/cc52ac0ee545c6318e9dd5b4e916572b86ac7e80) 後直接比對原廠與 MTK 錄檔的 13 筆解析區域。[原批次 11 例](reports/vk-resolve-regions.json.gz)雙向及 MTK 自播均與原生相同，每方向 8,671,232 bytes，另核對長度欄位。
- **07:42 暫停，07:49 恢復。** Vulkan 的 `00173528` 批次首例單獨通過。第 46 例的兩層 RGBA32F 共 32 MiB，超過觀測器原本的 16 MiB 上限。完整讀回後又發現缺少 `vkGetPhysicalDeviceFormatProperties2`，以及錄製器將 GPU 尚未寫完的影像誤記為主機上傳。[修正 ee616b2](https://github.com/cclwylin/MTKCarbon/commit/ee616b223c1166ebc14ffbe128bb4127d43341d2) 保留顯式 flush 與一般緩衝區追蹤，排除符合條件的獨立 optimal 影像自動取樣。大型單例另有暫存空間上限。[48 例共 68 次讀回](reports/vk-copy-image-mapping.json.gz)均已雙向相同。另 5 個單例兩向各 100,761,600 bytes，MTK 自播也相同。
- **07:50 暫停，07:51 恢復。** GLES 第 51 批的 `synchronization.inter_call.with_memory_barrier.image_write_read` 直接呼叫 `glDispatchCompute(512, 512, 1)`，超出播放器原設的 65,536 個工作群組。[修正 e10690d](https://github.com/cclwylin/MTKCarbon/commit/e10690d85f031f556263ccb9fc8ab475353c3ecd) 將直接派送上限調整為 262,144 組，各軸上限 65,535，並檢查錄製時的錯誤。原例重試的 1,048,576 bytes SSBO 與原生相同。[6 例獨立驗證](reports/gles31-sync-dispatch.json.gz)雙向各 6,291,456 bytes，MTK 自播也相同。整例超過 5 秒不觸發 `SlowTimeout`，仍只看 Mesa 單次直接繪製。
- **07:51 暫停，07:55 恢復。** Vulkan 的 `00173784` 批次有 3 例僅原廠錄至 MTK 播出現差異，首例為 `use_after_copy.a8b8g8r8_srgb_pack32.general.32x32x1_regions`。三例分別單跑均通過。以同一批 14 例做[記憶體追蹤對照](reports/vk-use-after-copy.json.gz)，原廠 `compare` 模式 13 輪中，MTK 播放有 2 輪與原生不同，原廠自播也有 3 輪不同。`page_guard` 的 13 輪及另外 3 個大型單例，原生、兩邊錄製時的讀回、兩向重播和原廠自播全部一致。[修正 b441156](https://github.com/cclwylin/MTKCarbon/commit/b441156ce7ac52f109f60dbf7905be27813d3b55) 僅對 `api.copy_and_blit.core.use_after_copy` 選用 `page_guard`，其他群組沿用 `compare`。[獨立測試 f022ee6](https://github.com/cclwylin/MTKCarbon/commit/f022ee650a3946ede33334a5869d122e233ae46a) 也按模式分組，保留檢查點順序。全量只重試 3 例，兩向均符合原生，另外 11 例原樣保留。

原批次與已解除的暫停記號保存在 `$WORK/resumed/` 下的 `gles-stencil-array`、`gles-state64`、`vk-resolve-regions`、`vk-resolve-layout`、`gles-sync-barrier`、`vk-use-after-msaa`。獨立對照均未加進全量統計。`make test` 通過 196 項 Python 測試及兩個 C++ 測試程式。

### 2026-12-21 07:13 台灣時間的 GLES 影像與紋理修正

- 第 46 批的 `dEQP-GLES31.functional.image_load_store.2d.store.rgba32f` 在交叉環境編譯失敗。三組單例的 QPA 都指出 Mesa 擴充被隱藏後無法使用 GLSL ES 3.20。[修正 ac14f06](https://github.com/cclwylin/MTKCarbon/commit/ac14f06d6ee011dc2a66c818c4edcf83f6f6e5b1) 為影像讀寫、同步和幾何著色器保留原生擴充，並補上帶符號整數和打包紋素的上傳大小、立方體陣列錄製與幾何狀態查詢。原例的 65,536 bytes SSBO 已通過雙向重試，07:17 恢復四個工作。原批次、暫停記號和單例保存在 `$WORK/resumed/gles-image-load`。
- [54 例獨立驗證](reports/gles31-image-uploads.json.gz)含 26 例影像讀寫、1 例同步、12 例立方體陣列，這 39 例雙向每方向各 2,869,248 bytes 均與原生相同，兩個播放器對同一份 MTK 錄檔的輸出也相同。15 例幾何狀態查詢沒有可比讀回，不算雙向成功。已核對全量批次中上述 26 例的讀回種類、長度和雜湊。獨立重測均不加進全量統計。詳見[重現方式](docs/TESTING.md#gles-31-影像讀寫與紋理上傳)。

### 2026-12-21 07:10 台灣時間的 UBO 陣列修正

- 第 45 批的 `dEQP-GLES31.functional.ubo.2_level_array.shared.float_vertex` 在 07:09:56 快照後觸發暫停。PVRCarbon 2026 R2 在四個單例的 32 筆 `glGetActiveUniformsiv` 中，每筆傳入 3 個索引，只記下第一個結果。MTK 播放器原先要求結果數等於索引數。[修正 1eb17b5](https://github.com/cclwylin/MTKCarbon/commit/1eb17b59c5e0a0e5950b3e1cbf7a47fc1781e55e) 仍查詢全部索引，接受單值或完整陣列，逐位元組核對錄檔中所有結果。空值、其他長度和數值不符仍會報錯。
- 第 45 批原例重試後兩向均符合原生 46,080 bytes，原生雜湊與暫停前相同。07:12 恢復四個工作，原批次和暫停記號留在 `$WORK/resumed/gles-ubo-array`。四份修正前的單例原廠錄檔已成功回放。[12 例獨立重測](reports/gles31-ubo-array.json.gz)涵蓋 float、vec2、vec3、vec4，各測頂點、片段和兩階段。每方向 552,960 bytes 均與原生相同，MTK 自播也一致。全量工作已逐例核對這 12 例，獨立重測不另計。修正後 `make test` 通過 187 項 Python 測試和兩組 C++ 測試。

### 2026-12-21 07:00 台灣時間的回歸修正

- **06:34 首次暫停，07:03 恢復。** `dEQP-GLES31.functional.shaders.builtin_functions.common.abs.float_lowp_geometry` 在原生批次通過，交叉測試卻因 Mesa 擴充被隱藏，無法編譯 GLSL ES 3.20。[`c730906`](https://github.com/cclwylin/MTKCarbon/commit/c7309061e81e124f8144399f6b02742c5cf3b8c0) 保留這組測項的原生擴充，支援幾何和細分著色器、patch 頂點數與圖形著色器的 SSBO 讀回。第 41 批首個失敗案例重試後，1,600 bytes 的 RGBA32UI 讀回雙向一致。[48 例獨立驗證](reports/gles31-shader-stages.json.gz)兩個方向各 58,800 bytes，均與原生相同，MTK 自播也全部一致。
- **07:05 再次暫停，07:08 恢復。** 第 43 批的 `tessellation.state_query.max_patch_vertices` 遇到未支援的 64 位元查詢。[`799efdf`](https://github.com/cclwylin/MTKCarbon/commit/799efdf315d438fc2de6b5278a92a5d055882a37) 補上細分狀態查詢和連結前的 `glProgramParameteri`。重試已排除指令錯誤，該例沒有影像或緩衝區讀回，仍歸為 `NoReference`。[50 例逐案核對](reports/gles31-tessellation.json.gz)中，37 例狀態查詢與 9 例座標測試無讀回，4 例繞序的 8 張影像雙向相同。
- 原始失敗批次、暫停記號和獨立重測保存在 `$WORK/resumed/gles-geometry` 與 `$WORK/resumed/gles-tess-query`。上表只計全量工作正式發布的結果。仍依 Mesa 單次直接繪製超過 5 秒才略過的規則執行。新增的 `SlowTimeout` 是 `dEQP-GLES2.functional.uniform_api.random.79`。本次 `make test` 通過 187 項 Python 測試和兩組 C++ 測試。見[測試條件和重現方式](docs/TESTING.md#gles-31-幾何與細分著色器)。

### 2026-12-21 06:23 台灣時間的修正與獨立重測

- [Vulkan 外部記憶體錄放 `d53e6c0`](https://github.com/cclwylin/MTKCarbon/commit/d53e6c02d551a5f8632e5dd43d19838393e86176) 支援 Linux `OPAQUE_FD` 匯出及同一裝置的匯入。10 例原廠錄製至 MTK 播放、MTK 自播都通過，共 24 筆 1,024 bytes 的讀回。原廠播放器對 MTK 與原廠自己的錄檔都在 `vkGetMemoryFdKHR` 回報 `Unimplemented`。這 10 例只能確認單向。另有 32 例沒有可比讀回、12 例一般緩衝區複製雙向通過。詳見[錄放證據](reports/vk-opaque-fd.json)。
- 上表只算全量交叉工作已發布的案例。06:23 的快照尚未走到這 10 例。獨立重測不加進總數。全量工作到達時會逐例重錄並執行原廠自播核對。只有錄製和可播放方向的讀回均符合原生結果、兩份檔案都能完整載入，且原廠對兩者只報同一個未實作指令時，才保留為已確認的單向 `cross_error`。其他問題仍會暫停。
- [原生測試修正 `50ab24c`](https://github.com/cclwylin/MTKCarbon/commit/50ab24c4def168c733fb896dcfcfcdcfc29aac99) 將兩個無繪製的長時間 descriptor pool 測項和 36 個受 Mesa 追蹤影響的外部記憶體匯入測項分批，改以 QPA 記錄時間上界。索引 207001、208913 的中斷紀錄及前綴都保留，兩例重試均通過。詳見[原生對照](reports/vk-native-pool-fd.json)。
- [X8_D24 三維影像複製](#vulkan-x8_d24-三維影像複製) 在統一主機記憶體初始化後，4 個原批次案例已雙向通過，仍比對所有位元組。`make test` 已通過 182 項 Python 測試與兩組 C++ 測試。執行條件和限制見[測試文件](docs/TESTING.md#vulkan-外部記憶體錄放)。

### 前次暫停與恢復紀錄

本次從 2026-12-20T20:44:53Z 的暫停點繼續。原生已處理 99,030 例，交叉已查 5,945 例，雙向相同 2,575 例。當時 Vulkan 已查 5,492 例、雙向相同 2,201 例，GLES 已查 453 例、雙向相同 374 例。這些既有結果已包含在上表。恢復後採用 `3912b1a` 的錄放程式，保留新舊建置各自的結果。dEQP 沿用驅動回報的對齊值，沒有開啟 Sascha 選項 `--align-buffers`。歷史工作區的 30,966 例及先前 GLES 獨立重測的 76 例均未加計。

Vulkan 的 `api.command_buffers.bad_inheritance_info_*` 有四例原廠錄製失敗。已核對 `invalid_type`、`random`、`random_cont`、`random_data` 各自的原生 Pass、非空讀回及反向錄放 SHA-256。`invalid_type` 單例重測仍相同。四例均保留為 `cross_error`，只算 MTK 錄 → 原廠播成功。該批另有 `valid_nonsense_type` 雙向成功。本次快照未見其他交叉錯誤或內容差異。原始批次、重測和暫停記號保存在工作區。

[進度檢查修正 `9168205`](https://github.com/cclwylin/MTKCarbon/commit/9168205ba9ce50e68b5fe594c965c642a9f80e61) 新增 `--current-run`，依本輪 Vulkan API 已發布批次核對摘要、測項名稱、索引與讀回雜湊。歷史 3,025 筆修復清單仍可用原指令完整稽核。`make test` 已通過 170 項 Python 測試及 C++ 查詢測試。

Vulkan compute 的 2,252 例原生 Pass 均已檢查，2,201 例雙向相同、51 例無讀回。GLES 3.1 的 `functional.compute` 已查完 195 例，其中 194 例雙向相同，`basic.empty` 沒有可比對的讀回。[這些案例](reports/deqp-compute-cross.json.gz)已列入上表。這兩組 compute 結果取得於 Sascha 錄製修正合併前。

原生 Pass 才進入交叉錄放。兩方向各自建立 `.pvrcbn`，將實際讀回和原生結果逐位元比對。影像包含 alpha 和浮點原始位元，另核對讀回數量、長度、順序與適用的矩形範圍。無參考值、單向相同、未完成及驅動計時測項都不算雙向成功。原生 Fail 與錄放錯誤分開處理。

## Sascha 90 錄檔大小

[30 例逐案分析](reports/sascha90-outliers.md)顯示，舊版超過 1% 的 30 例全部縮小差距，其中 **14 例進入 1% 內**。原先達標的 60 例都維持達標。預設組的 30 例絕對差合計從 84,380 降至 19,855 bytes。開啟 `--align-buffers` 後降到 15,516 bytes。兩組都還有 16 例超過 1%。

| 90 例完整錄檔 | 原廠 bytes | MTK bytes | 總差率 | 逐案絕對差合計 bytes | 相差 ≤1% |
| --- | ---: | ---: | ---: | ---: | ---: |
| [前次 Zstandard](reports/sascha90-sizes.csv) | 893,383,656 | 893,210,465 | −0.019386% | 221,745 | 60/90 |
| [本次預設](reports/sascha90-vulkan-sizes.csv) | 893,382,336 | 893,348,178 | −0.003823% | 92,028 | 74/90 |
| [本次 256 bytes 對齊](reports/sascha90-aligned-sizes.csv) | 893,382,336 | 893,353,068 | −0.003276% | 90,068 | 74/90 |

- **播放驗證**　[預設組雙向 180/180](reports/sascha90-vulkan.csv) 共 18,641,408 bytes，含 alpha 均為 0 bit 差異。MTK 自播 90/90，9,320,704 bytes 也相同。[對齊組](reports/sascha90-aligned.csv)沿用本次原廠檔、原廠錄至 MTK 播的結果及離屏例。其餘 89 例由 MTK 重新錄製，原廠播放和 MTK 自播均符合原生畫面。兩組共用的結果只算一次。[自播及控制資料](reports/sascha90-vulkan-checks.json.gz)保留逐檔雜湊。
- **錄製修正**　[`f940325`](https://github.com/cclwylin/MTKCarbon/commit/f940325ac6954f5ab5dc9ce9f220b7e67b32a216) 補上裝置能力、應用程式查詢、除錯標記、稀疏影像需求和離屏命令，修正錄製設定與首次上傳的零頁合併。30 例各自和原廠逐一比對，共 16,757 個公開 Vulkan 呼叫，名稱和順序全部相同。參數、位址和壓縮結果仍有差異。
- **選用對齊**　[`8368e06`](https://github.com/cclwylin/MTKCarbon/commit/8368e060530f65f7accdd65e40d50ec0376e6a95) 新增 `record --profile full --align-buffers`。只提高應用程式看到的 texel、uniform、storage buffer 偏移對齊下限，預設沿用驅動值。`dynamicuniformbuffer` 的完整檔案差距由 −27.23% 縮至 −1.18%。這項設定會影響應用程式的配置，未套用至 dEQP。
- **剩餘差異**　預設組最大比例差為 `dynamicuniformbuffer`。對齊組最大為 `renderheadless`，從前次 −71.47% 縮至 −12.32%。其他小檔受檔頭、layer 和擴充列舉影響明顯。兩組原本 30 例從 `vkCreateDevice` 起的命令解壓長度分別有 29 例和 30 例相同。全套最大絕對差仍是 `vertexattributes`，預設大 24,451 bytes。全套 90 例有 78 例絕對差改善，12 例變大。
- **重測**　Debian 13、Mesa lavapipe、Vulkan SDK 1.4.309、PVRCarbon 2026 R2，沿用相同 90 個執行檔與首幀設定，僅 `computecullandlod` 使用原有同步修正。`make test` 通過 166 項 Python 測試及 C++ 查詢測試。另驗證舊的離屏範例與新錄製的 Deflate 檔均能重播。參見[重現步驟](docs/TESTING.md#sascha-90-錄檔大小)。工作區保留 `/workspace/sascha/final`、`/workspace/sascha/close90` 及 `/workspace/sascha/aligned90`。對齊組有連結指向 `close90`。

### 前次 Deflate 與 Zstandard 比較

[新版錄製器 `892685e`](https://github.com/cclwylin/MTKCarbon/commit/892685eacb1ba11ec01a29504a0aab1612b93d2b) 的 90 份 `.pvrcbn` 合計比 PVRCarbon 小 **173,191 bytes（0.0194%）**。兩次獨立錄製的原生畫面逐例相同。兩輪各 180 個方向、18,641,408 bytes 均為 0 bit 差異，包含 alpha。新版另以 MTK 自播 90 份 MTK 錄檔，9,320,704 bytes 均相同。

| 測試 | 原廠 bytes | MTK bytes | 總差率 | 逐案絕對差合計 bytes | 相差 ≤1% |
| --- | ---: | ---: | ---: | ---: | ---: |
| [原版 Deflate](reports/sascha90-deflate-sizes.csv) | 893,383,313 | 944,202,255 | +5.6884% | 55,052,932 | 9/90 |
| 原版副本只改用 Zstandard | 893,383,313 | 893,519,955 | +0.0153% | 837,174 | 53/90 |
| [新版直接錄製](reports/sascha90-sizes.csv) | 893,383,656 | 893,210,465 | −0.0194% | 221,745 | 60/90 |

兩輪各用相同的執行檔、素材、驅動和首幀設定重新錄製，原廠總量也相差 343 bytes。中間一列用原版 MTK 錄檔的副本驗證壓縮效果，逐一解壓核對內容的 SHA-256，未計入播放次數。總差率以各輪原廠總量為分母。重壓副本的總差率更接近零，新版直接錄製的逐案絕對差合計最小，較原版降低 **99.60%**。

- **逐案差距**　與原版相比，86 例更接近原廠。另 4 例為 `multiview`、`textoverlay`、`texturesparseresidency`、`viewportarray`。新版共 84 例較小、6 例較大，沒有完全等長的檔案。最大位元組差距是 `vertexattributes`，MTK 大 22,685 bytes（0.0153%）。
- **離屏案例**　相對差距最大的是 `renderheadless`。原廠 6,726 bytes，專用模式 1,919 bytes，減少 71.47%。專用模式重建固定繪圖流程，省略部分查詢和上傳步驟。另用 `full` 層及離屏觀測器錄製同一程式，取得 5,175 bytes，兩邊播放均與原生相同。此補測未替換主表的專用模式。
- **實作**　`full` 和 `renderheadless` 預設以 4 MiB 分塊寫入可定位的 Zstandard。`full` 另記錄真實裝置能力，並把大於 256 KiB 的映射更新放入同一 ZIP 的資料成員。兩側各有 71 例帶外部資料。原廠另有 3 例分開儲存各執行緒的指令，MTK 將指令寫入同一條串流。原廠與 MTK 的查詢、描述欄位及記憶體更新範圍仍可不同。ZIP 目錄所列解壓總量分別是 2,140,103,964 與 2,130,511,756 bytes。
- **讀取修正**　[`68d7c71`](https://github.com/cclwylin/MTKCarbon/commit/68d7c7158238993fbeb631451137ac67ae44c9d7) 修正未對齊外部更新的下一筆 UID 位置。另測 13 筆外部更新，含長度欄位共 7,221,606 bytes，原廠與 MTK 的 Zstandard、Deflate 三份資料逐位元組一致。
- **重現**　依[測試說明](docs/TESTING.md#sascha)建置與執行 `tests/sascha90.sh`。只有 `computecullandlod` 使用 `sync_cull.sh` 同步修正。89 例取 160×90 首幀，另 1 例為 1024×1024。見[新版雙向結果](reports/sascha90-zstd.csv)、[逐案大小](reports/sascha90-sizes.csv)及[兩輪雜湊、重壓對照與補測](reports/sascha90-size-checks.json.gz)。本機資料保存在 `/workspace/sascha/deflate` 與 `/workspace/sascha/final`。

## dEQP 修正與驗證

### Vulkan X8_D24 三維影像複製

[`63e2f1e`](https://github.com/cclwylin/MTKCarbon/commit/63e2f1ecc7d2549f87fc31c4df34e06a981d31f9) 修正測試環境中未初始化的 X8 資料。首例是 `dEQP-VK.api.copy_and_blit.copy_commands2.image_to_image.all_formats.depth_stencil.3d_to_3d.x8_d24_unorm_pack32_x8_d24_unorm_pack32.general_general`，索引 29458。修正前四種布局各測兩輪，每次原生與兩邊錄製各有 2 個 X8 位元組不同，兩邊各自錄製與交叉播放則一致。所有 24 次獨立對照的 D24 深度值相同。

原生、兩個錄製程序與兩個播放器統一使用既有配置 `MALLOC_PERTURB_=42`、`glibc.malloc.tcache_count=0`。初始 X8 內容改變，雜湊隨之改變。原始失敗紀錄保留於批次的 `previous`。重測比較完整 16,384 bytes，包含 X8。四種布局兩輪共 8/8 雙向相同。另測 core 和 dedicated_allocation 共 8/8 相同。全量批次的 29458 至 29461 均通過，獨立測試不重複加計。見[原始失敗及重測證據](reports/vk-x8-3d.json)與[重現條件](docs/TESTING.md#x8_d24-三維影像複製)。

### GLES 繪圖緩衝區與 Vulkan 稀疏資源

[8f8297c](https://github.com/cclwylin/MTKCarbon/commit/8f8297cd2338362d775b670d2d058bd4d94d64bc) 修正 GLES3 的 `draw_buffers_indexed`。首個失敗案例是 `dEQP-GLES3.functional.draw_buffers_indexed.overwrite_common.common_enable_buffer_enable`。原廠錄檔中的 `glEnableiOES` 在 MTK 播放時停在 `0x0200032c`。反向錄製也會漏掉各繪圖緩衝區的混色與遮罩設定。

| 獨立重測 | 原廠錄 → MTK 播 | MTK 錄 → 原廠播 | 雙向相同 |
| --- | ---: | ---: | ---: |
| 修正前 `3e59dc8` | 0/76 | 42/76 | 0/76 |
| 修正後 `8f8297c` | 76/76 | 76/76 | 76/76 |

每個方向核對 302 次讀回，共 13,107,200 bytes。76 例的原生參考雜湊在修正前後一致。另通過 163 項單元測試及 `bash tests/trim_gles.c` 的整幀與單次繪製裁切比對。詳見[逐例資料](reports/gles-draw-buffers-indexed.json.gz)及[重測指令](docs/TESTING.md#gles3-各繪圖緩衝區的混色與色彩遮罩)。

在 Vulkan 原生篩選中，啟用 Gallium trace 時，`max_size_sparse` 收到 SIGSEGV，四種稀疏緩衝區繫結案例則收到 SIGBUS。針對這些案例，原生篩選改用既有的 QPA 計時上界，保留原本的 Pass 或 Fail 判定。單例重測皆通過，觀測器未取得讀回。詳見[最大稀疏緩衝區](reports/vk-max-size-sparse.json)和[稀疏繫結對照](reports/vk-sparse-buffer-creation.json)。

`api.buffer_memory_requirements` 的四組稀疏旗標也各有一例重現 SIGBUS。[`5a70fcc`](https://github.com/cclwylin/MTKCarbon/commit/5a70fcc1203252e8f6e4e10922352936e1cac30f) 套用同一種原生分批方式。[160 例重測](reports/vk-sparse-requirements.json.gz)中有 128 例 Pass、32 例 NotSupported。

## 如何續跑

本輪使用 Debian 13 x86-64、Python 3.12、Vulkan headers 與 registry 1.4.309、Mesa 25.0.7 lavapipe / llvmpipe、PVRCarbon 0.17（26.2@4801535a0756）。使用單一 Vulkan ICD，`LP_NUM_THREADS=1`、`OMP_NUM_THREADS=1`。

- Vulkan 使用 VK-GL-CTS `c9056165c920332b4a208142a567b50b7fe3ed51`。Mesa CI 的 `mesa/mesa/debian/x86_64_test-vk` 圖層 SHA-256 為 `462b32de9addec4e0f83b6bffbf38ecb09e833ab3f14fe5f9b15748f7b338afc`。使用 `deqp-vk-main/external/vulkancts/modules/vulkan/` 下的 `deqp-vk` 與同版 `vulkan/` 資源。
- GLES 使用 `5a753600d05655bbd0284675ef50f7ed062106a7`。新機可用 `python3 tests/get_gles_suite.py "$GLES_SUITE"` 取得並驗證三個模組。
- 在本輪的雲端工作區，可用下列指令檢查進度。環境設定檔與批次目錄保存在該機器，GitHub 只收錄原始碼、測試和選定的比對資料。

```bash
cd /workspace/MTKCarbon
source /workspace/mtk-env.sh
python3 tests/progress.py --scratch "$WORK"
python3 tests/deqp_report.py --scratch "$WORK"
if test -f "$MTK_DEQP_PAUSE"; then cat "$MTK_DEQP_PAUSE"; fi
```

[定期報告](docs/TESTING.md#每半小時進度報告)按台灣時間每小時的整點與半點更新。正式報告以 `python3 tests/deqp_report.py --scratch "$WORK" --write` 核對已發布批次並更新本頁及 JSON。若有新修正，請保留原始失敗證據及重測結果。

本機 `$WORK` 是 `/workspace/deqp-run`。四個目錄為 `fullvk`、`fullvk-cross`、`fullgles`、`fullgles-cross`。本次已把 `user-request` 暫停記號及當時四份摘要歸檔到 `$WORK/pauses/20261220T214738Z/`。四份日誌為 `native-vk.log`、`cross-vk.log`、`native-gles.log`、`cross-gles.log`。可用 `ps -o pid,etime,stat,args -p "$(cat "$WORK/pids")"` 核對現有程序。若程序狀態為 `Z`，代表它已退出。工作仍在執行時不要重複啟動。

若出現新暫停記號，先保留原始批次並依[修復重測流程](docs/TESTING.md#修復後再進入下一輪)單獨重現、修正及核對原始讀回。四個工作都退出後，執行 `python3 tests/regression_phase.py "$WORK" --current-run`。確認結果為 `deqp`、問題已核對且四個工作鎖均已釋放，再將該次記號另名歸檔，執行下列命令從現有批次恢復。若回報 `repair`，先排查未解決的差異與技術錯誤。

```bash
mkdir -p "$WORK/resumed"
nohup setsid -f bash "$WORK/continue.sh" >> "$WORK/resumed/launcher.log" 2>&1 </dev/null
```

若雲端工作中斷且未建立暫停記號，仍先核對進度、日誌和四個工作鎖。只在所有工作都已退出且狀態為 `deqp` 時使用上述啟動命令。部分工作仍在執行時只補啟缺少的工作。啟動後核對各摘要和新批次確實持續更新。

新機請依[建置說明](README.md#建置與使用)和[全量流程](docs/TESTING.md#全量-deqp-執行)建立新目錄。四個工作共用 `export MTK_DEQP_PAUSE="$WORK/repair-request.json"`。整批檢查點只保存在工作區，GitHub 的統計快照無法取代它們。

## 原始碼導覽

| 要追查的流程 | 起點與資料流 |
| --- | --- |
| 指令與設定 | [MTKCarbon](MTKCarbon) 的 `record`、`inspect`、`play` 負責選擇模式與輸出結果。`auto` 依程式名及指令特徵判斷。一般 Vulkan 應用可明確指定 `--profile full`。 |
| 錄檔格式 | [capture_zip.py](capture_zip.py) 寫入 ZIP 成員，[bundle.py](bundle.py) 解壓並驗證資料。[reader.py](reader.py) 解析中繼資料和區塊，[writer.py](writer.py) 提供共用寫入函式。`inspect --calls` 僅列出候選指令，詳見[格式筆記](docs/FORMAT.md)。 |
| Vulkan | [full.py](full.py) 啟用錄製層並封裝事件。[full_stream.py](full_stream.py) 合併各執行緒指令及外部資料，交給 `native/mtk-full` 重播。[Makefile](Makefile) 以 `vk.xml`、`native/opcodes.json` 和兩支 `gen_*.py` 產生 C++，修改編解碼器時要改產生器或標頭檔。 |
| 讀回與專用模式 | `tests/rgba` 和 `tests/aster_readback` 在執行時負責畫面與離屏緩衝區讀回。另有 `transfer`、`clear`、`compute`、`triangle` 等專用模式，只重建特定工作負載。 |
| EGL / GLES | [native/gles_layer.cpp](native/gles_layer.cpp) 攔截並轉送呼叫，[gles_record.py](gles_record.py) 封裝事件，[gles_play.py](gles_play.py) 透過 ctypes 在本機 EGL 重建物件和執行指令。 |
| 轉檔與裁切 | [trim.py](trim.py) 協調 GFXReconstruct、[rdc_live.py](rdc_live.py) 與 [gles_trim.py](gles_trim.py)。不同輸入與限制見[裁切說明](docs/TRIM.md)。 |
| 測試 | `examples/` 有六份小型錄檔。`tests/*_all.py` 執行原生篩選，`tests/*_all_cross.py` 讀取原生 Pass 並交叉錄放。`reports/` 保留部分已完成實驗的證據。 |
