# Sascha 原先相差超過 1% 的 30 例

舊版採用 [e0daf1c 的 90 例報告](sascha90-sizes.csv)。本次按同一份名單重新錄製與播放，30 例的絕對差全數縮小。MTK 預設的逐例絕對差合計從 **84,380 降至 19,855 bytes**，減少 76.47%。改用 `--align-buffers` 的對照為 **15,516 bytes**，減少 81.61%。兩組各有 14 例進入 1% 內。

## 逐例結果

按本次預設的相對差距排序。百分比為各次完整 MTK 檔減原廠檔，再除以同次原廠檔大小。負值表示 MTK 較小。「少錄查詢」是舊版比原廠少的 `vkGet*` 與 `vkEnumerate*` 次數。最後一欄註明本次預設的記憶體更新或個別修正。「順序」表示映射更新的順序不同，範圍與內容的集合相同，重複次數也相同。

| 案例 | 少錄查詢 | 舊版 | 預設 | 256 B 對齊 | 預設差距 bytes | 更新比對或修正 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `dynamicuniformbuffer` | 28 | -30.55% | -27.23% | -1.18% | -4,564 | 矩陣步距 |
| `renderheadless` | 22 | -71.47% | -12.32% | -12.32% | -826 | 還原離屏錄製流程 |
| `triangle` | 28 | -17.62% | -6.36% | -6.52% | -455 | 相同 |
| `trianglevulkan13` | 27 | -33.09% | -5.54% | -5.67% | -476 | 相同 |
| `texturesparseresidency` | 37 | -14.71% | -5.05% | -4.78% | -542 | 補齊稀疏影像需求 |
| `meshshader` | 24 | -29.74% | -4.96% | -4.49% | -437 | 相同 |
| `computeraytracing` | 28 | -9.84% | -3.89% | -3.69% | -501 | 相同 |
| `raytracingbasic` | 40 | -28.89% | -3.87% | -3.88% | -403 | 加速結構位址 |
| `raytracingsbtdata` | 40 | -27.65% | -3.73% | -3.81% | -405 | 加速結構位址 |
| `raytracingcallable` | 41 | -27.69% | -3.48% | -3.80% | -386 | 加速結構位址 |
| `descriptorindexing` | 92 | -23.83% | -2.95% | -2.57% | -366 | 相同 |
| `gears` | 28 | -5.32% | -2.33% | -2.28% | -433 | 相同 |
| `negativeviewportheight` | 32 | -5.52% | -1.84% | -1.98% | -434 | 相同 |
| `pushconstants` | 31 | -1.62% | -1.49% | -1.40% | -950 | 相同 |
| `raytracingintersection` | 41 | -4.44% | -1.10% | -0.67% | -697 | 加速結構位址 |
| `radialblur` | 40 | -3.10% | -1.06% | -0.98% | -490 | 順序 |
| `viewportarray` | 42 | -3.07% | -0.97% | -1.32% | -452 | 順序 |
| `multiview` | 46 | -6.38% | -0.97% | -1.02% | -475 | 順序 |
| `shadowmappingomni` | 66 | -2.42% | -0.62% | -0.67% | -495 | 順序 |
| `textoverlay` | 35 | -2.10% | -0.59% | -0.65% | -446 | 相同 |
| `inlineuniformblocks` | 31 | -4.37% | -0.52% | -0.53% | -350 | 相同 |
| `pipelines` | 97 | -2.45% | -0.48% | -0.52% | -640 | 順序 |
| `dynamicstate` | 98 | -3.46% | -0.46% | -0.51% | -627 | 順序 |
| `oit` | 42 | -2.40% | -0.46% | -0.58% | -310 | 相同 |
| `distancefieldfonts` | 32 | -1.33% | -0.44% | -0.41% | -536 | 合併 233 頁零值 |
| `debugprintf` | 97 | -2.42% | -0.44% | -0.41% | -584 | 順序 |
| `shaderobjects` | 97 | -3.41% | -0.43% | -0.36% | -577 | 順序 |
| `raytracingpositionfetch` | 110 | -3.77% | -0.42% | -0.43% | -578 | 加速結構位址 |
| `debugutils` | 173 | -3.10% | -0.41% | -0.46% | -882 | 補 238 次偵錯呼叫，順序 |
| `inputattachments` | 101 | -2.52% | -0.40% | -0.40% | -538 | 補 4 次偵錯呼叫，順序 |

## 差距從哪裡來

**呼叫與初始化。** 舊版 29 個 `full` 案例共少錄 1,624 次查詢與 242 次偵錯標籤或物件命名。另 1 例 `renderheadless` 原先只重建 74 個呼叫，現在依實際流程記錄 138 個呼叫，包含 staging copy 和線性影像讀回。兩組的 30 例用 PVRCarbonToTxt 匯出各 16,757 個公開 Vulkan 呼叫，逐例名稱與排列和原廠一致。這項比對不涵蓋參數或內部記錄。`texturesparseresidency` 還補錄了建立影像時的 72 bytes 稀疏記憶體需求。

**檔頭與擴充清單。** 原廠寫入完整路徑、命令列、版本及工具設定。MTK 寫入自身設定、系統資訊、程序和輸出檔的基本名稱。將檔頭單獨用相同 Zstandard 設定壓縮時，預設 MTK 小 233–268 bytes。29 個 `full` 案例的 instance layer 清單原始長度少 548 bytes，原廠 layer 另宣告兩個除錯擴充。`renderheadless` 多啟用一個 MTK 層，因此只少 4 bytes。

原廠回報給應用程式的裝置擴充另含 `VK_EXT_debug_marker`、`VK_EXT_debug_utils` 和 `VK_EXT_tooling_info`。MTK 保留驅動提供的 `VK_AMDX_shader_enqueue`。每次完整列舉淨差兩項，每項 268 bytes。29 例各列舉兩次，少 1,072 bytes。離屏案例列舉一次，少 536 bytes。這些是解壓後的長度。壓縮器會跨欄位共用資料，個別區段重壓結果不能直接相加推算檔案大小。

**記憶體更新。** 預設組兩側均有 1,342 筆。逐筆比較映射內偏移、長度與 SHA-256 後，14 例順序與資料相同，10 例只有順序不同。另 5 個光追案例各有一筆 64 bytes 的 `VkAccelerationStructureInstanceKHR` 不同，差異都在最後 8 bytes 的 `accelerationStructureReference`。裝置位址會隨執行改變。`distancefieldfonts` 之前在 233 頁零值之間把一段上傳分成五筆，此次兩側都得到 7 筆共 1,726,860 bytes。

**動態 uniform buffer。** `dynamicuniformbuffer` 在 lavapipe 上的原生最小對齊為 16 bytes，每個矩陣佔 64 bytes。原廠預設要求 256 bytes，125 個矩陣因而多用 24,000 bytes。MTK 開啟 `--align-buffers` 後，四次更新的長度由 192、144、8,000、128 變成 192、144、32,000、128，與原廠相同。完整錄檔仍小 198 bytes。反向控制只關閉原廠的 `PVRCARBON_align_recommended` 時，原廠的四筆更新和預設 MTK 逐筆雜湊相同。關閉對齊的原廠檔只作診斷。

**離屏記憶體查詢。** `renderheadless` 兩邊都只有一個有效 memory type 和一個有效 heap。原廠七次查詢的固定長度陣列在有效範圍外共有 1,655 個非零 bytes。只在記憶體中的副本清零這些欄位後，原廠 calls 成員按相同設定重壓從 6,546 降至 6,048 bytes，MTK 維持 5,720 bytes。這一項解釋了完整檔案 826 bytes 差距中的 498 bytes。MTK 保持未使用欄位為零。

## 原先達標的 60 例

60 例仍全部在 1% 內，48 例絕對差縮小。以下 12 例的絕對差變大，最大相對差仍低於 0.12%。

| 案例 | 舊版差距 bytes | 預設差距 bytes | 預設相對差 |
| --- | ---: | ---: | ---: |
| `computecullandlod` | -190 | -459 | -0.0781% |
| `deferred` | -23 | -538 | -0.0034% |
| `deferredmultisampling` | +136 | -614 | -0.0045% |
| `deferredshadows` | +128 | -620 | -0.0045% |
| `gltfskinning` | +315 | -470 | -0.0851% |
| `hdr` | +699 | -2,343 | -0.0110% |
| `pbribl` | +314 | -2,962 | -0.0072% |
| `pipelinestatistics` | -949 | +1,352 | +0.1169% |
| `specializationconstants` | -595 | -761 | -0.0598% |
| `texturecubemap` | -682 | -2,135 | -0.0392% |
| `texturecubemaparray` | -685 | -1,874 | -0.0455% |
| `vertexattributes` | +22,685 | +24,451 | +0.0165% |

## 核對方式

[預設明細](sascha90-vulkan-outliers.csv)及[對齊明細](sascha90-aligned-outliers.csv)列出各欄原始長度差、舊版缺少的呼叫及個別區段重壓差。`raw_from_create_device` 是從 `vkCreateDevice` 到結尾的命令長度差，預設 29/30 為零，對齊後 30/30 為零。兩組的外部資料成員解壓長度均逐例相同。`zstd_from_create_device` 只重壓這段命令，排除檔頭、初始化、ZIP 目錄及外部資料。檔案達標率始終用完整錄檔計算。

另見[映射更新](sascha90-vulkan-uploads.csv)、[自播雜湊與個別控制](sascha90-vulkan-checks.json.gz)、[重現步驟](../docs/TESTING.md#sascha-90-錄檔大小)及[交接紀錄](../handoff.md)。不同錄製的位址、未使用欄位及資料順序可能改變，接近 1% 的案例可能跨越門檻。
