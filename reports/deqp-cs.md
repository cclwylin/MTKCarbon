# dEQP Vulkan 計算著色器雙向錄放

在 Linux x86-64、Mesa lavapipe 和 PVRCarbon 2026 R2 上，**3,962 個可比對測項在兩個方向各通過 3,962 例，差異均為 0 位元**。每個方向比較 4,311 段記憶體，共 9,427,533 位元組。使用未修改的 `deqp-vk`，版本 `c9056165c920332b4a208142a567b50b7fe3ed51`。每批兩套錄製器各產生一份錄檔，兩套播放器分別載入對方的錄檔，直接執行 Vulkan。回放期間不啟動 dEQP。

包含獨立的 basic 篩選在內，按完整名稱去重後，原版 dEQP 共執行 4,384 例。3,963 例原生通過，另外 421 例為 NotSupported。通過者只有 `compute.pipeline.basic.empty_shader` 沒有可比對的記憶體資料，未列入逐位元驗證。五批交叉錄放的測項名稱互不重複。工作群組清零等測項可產生相同結果，3,962 例共觀察到 1,983 種不同的輸出內容。

| 批次 | 原廠錄製 → MTK 播放 | MTK 錄製 → 原廠播放 | 讀回段數 | 每方向位元組 | 紀錄 |
| --- | ---: | ---: | ---: | ---: | --- |
| [基本運算及清零](deqp-cs.json) | 1,000 | 1,000 | 1,005 | 2,711,472 | [逐案](deqp-cs.csv) |
| [飽和累加點積及特化常數](deqp-cs-accumulate.json) | 1,000 | 1,000 | 1,000 | 531,200 | [篩選](deqp-cs-accumulate-screen.csv)、[逐案](deqp-cs-accumulate.csv) |
| [SPIR-V 型別、轉換與索引等](deqp-cs-expanded.json) | 1,771 | 1,771 | 1,915 | 5,252,277 | [篩選](deqp-cs-expanded-screen.csv)、[逐案](deqp-cs-expanded.csv) |
| [多裝置、間接派送及內建變數等](deqp-cs-extra.json) | 112 | 112 | 183 | 902,572 | [篩選](deqp-cs-extra-screen.csv)、[逐案](deqp-cs-extra.csv) |
| [Amber 同調記憶體](deqp-cs-amber.json) | 79 | 79 | 208 | 30,012 | [篩選](deqp-cs-amber-screen.csv)、[逐案](deqp-cs-amber.csv) |

按頂層群組統計，`compute` 共有 708 例，包含 basic 79 例、zero_initialize_workgroup_memory 594 例、indirect_dispatch 24 例及 builtin_var 11 例。另有 3,254 例屬於 `spirv_assembly.instruction.compute`。這些是測項數，與畫面幀數分開計算。

[原生篩選紀錄](deqp-cs-basic-screen.csv)涵蓋全部 86 例 `compute.pipeline.basic` 及 36 例 `spirv_assembly.instruction.compute.ldexp`。basic 有 66 例可在記憶體失效時讀回，包含 `copy_ssbo_bounds` 及 `indirect_after_base_dispatch`。另 14 例通過但沒有此類讀回，6 例 NotSupported。ldexp 全部通過但沒有此類讀回。以 Amber 的同步點另測這 50 例及第三、第四批的 30 例 NO_READBACK，其中 79 例成功讀回並通過雙向比對。

## 驗證方式

1. 先在無錄製器的情況下執行原版 dEQP。檢查 QPA 版本、測項名稱、順序和原生結果。只有原生 Pass 且有讀回的案例進入雙向測試。
2. 錄製時將觀測層放在錄製器與驅動程式之間。預設在每次 `vkInvalidateMappedMemoryRanges` 成功後取出已映射記憶體的指定範圍。dEQP 輸出測項標題時的日誌位置用來歸屬各段資料，並與 QPA 核對。
3. Amber 模式只用於此處 lavapipe 上的同調記憶體。追蹤包含派送或繪圖的命令緩衝區，等到該次提交使用的 fence 等待成功，立即按映射順序讀出所有仍有效的範圍，包括輸入及輸出。此批共觀察 84 次等待。觀測層假設單執行緒、每次提交一個命令緩衝區且有單獨的 fence，單段上限 16 MiB。
4. 同時比較原生執行、兩次錄製當下及兩次交叉回放的資料。每段長度與內容都必須相同，兩個方向分別逐位元 XOR 計算差異。位元組統計排除觀測層附加的長度欄。驗證範圍限於主機可見資料，不涵蓋所有 GPU 暫存值。
5. 在間接派送測項中，原廠錄製器的預設對齊設定會把儲存緩衝區的最小偏移對齊從 16 提升到 256 位元組。設定 `PVRCARBON_align_recommended=false` 後重新錄製，兩個方向和原生執行使用相同的資料間距。比對時保留完整資料。

## 重現方式

將 `DEQP` 設為對應版本執行檔，`PVR` 設為原廠工具安裝目錄，`VK_DRIVER_FILES` 設為 lavapipe ICD 清單路徑。將 `CTS_VULKAN_DATA` 指向對應版本的 `external/vulkancts/data/vulkan` 資料目錄，內含 Amber 資源。需要 Vulkan 開發標頭、C++17 及 Python 3.10 以上。從專案根目錄執行，每批使用新的結果目錄。

```sh
make
python3 tests/deqp_cs/run.py "$DEQP" "$PVR" cs-results
python3 tests/deqp_cs/run.py "$DEQP" "$PVR" cs-accumulate --caselist tests/deqp_cs/accumulate.txt
for batch in expanded extra; do
    python3 tests/deqp_cs/run.py "$DEQP" "$PVR" "cs-$batch" --data "$CTS_VULKAN_DATA" \
        --caselist "tests/deqp_cs/$batch.txt"
done
python3 tests/deqp_cs/run.py "$DEQP" "$PVR" cs-screen --data "$CTS_VULKAN_DATA" \
    --caselist tests/deqp_cs/basic-screen.txt --screen-only
python3 tests/deqp_cs/run.py "$DEQP" "$PVR" cs-amber --data "$CTS_VULKAN_DATA" \
    --caselist tests/deqp_cs/amber.txt --amber
```

預設執行[首批固定清單](../tests/deqp_cs/cases.txt)，要求原生全數通過且有讀回才繼續。使用 `--caselist` 時，每行列出一個完整測項名稱，程式先做原生篩選，保存逐案狀態，再以通過且有讀回的測項重新執行原生及雙向錄放。錄放失敗不會回頭刪改清單。`--screen-only` 只做原生篩選。`--report-only` 從既有輸出重新驗證原始資料及產生報告。
