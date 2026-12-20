# Vulkan 光線查詢的輔助播放測試

本測試使用 Linux x86-64、Mesa llvmpipe（LLVM 19.1.7）、PVRCarbon 0.17（26.2@4801535a0756）及 dEQP Vulkan 版本 `c9056165c920332b4a208142a567b50b7fe3ed51`。取目錄中 `ray_query` 家族的前八項，使用同一個測試程式及資料目錄，分別以單項和整批執行。

| 路徑 | 逐項讀回相符 |
| --- | ---: |
| 原廠錄製 → MTKCarbon 播放，每項獨立執行 | 8/8 |
| MTKCarbon 錄製 → 原廠播放，每項獨立執行，未做相容性處理 | 5/8 |
| MTKCarbon 錄製 → 原廠播放，整批啟用下述相容性處理 | 8/8 |

未做相容性處理時，原廠播放器在兩項 `dynamic_indexing` 及一項 `no_geometries_bottom` 上收到 SIGSEGV，整批播放也中斷。原廠自錄自播的部分重現紀錄請見[光線查詢報告](../../reports/ray-query.md)。另外對 `no_geometries_bottom` 使用原廠錄檔及同一個讀回觀測層，原廠播放也收到 SIGSEGV。這些對照無法確定故障發生在播放器或驅動的哪一段。

## 相容性處理

- `run.py` 用原廠 `PVRCarbonToTxt --single-line` 從錄檔取得加速結構的建立順序、類型、大小及原始查詢位址。測試層 `relocate.cpp` 核對建立順序與參數，向播放裝置查詢實際位址，只替換 `vkCmdUpdateBuffer` 上傳副本中可對應到有效加速結構的完整 64 位元位址。遇到無法對應的值就終止。八項合計有 1,212 次建立，兩次上傳各 500 個位址。兩項 `dynamic_indexing` 單獨啟用此層也都符合。
- `--normalize-empty` 另產生一份測試錄檔。針對這個 dEQP 與 lavapipe 配置，`empty.py` 檢查底層加速結構、稀疏記憶體綁定、頂點和暫存緩衝區的關聯。把零個幾何結構的建置改寫成一個含零個圖元的三角形幾何結構。沿用程式查詢的頂點位址，在已綁定的 4 KiB 分頁內將儲存緩衝區與結構大小從 96 增至 192 位元組。這項處理會改變 Vulkan 呼叫參數。共有 32 次改寫，均屬 `no_geometries_bottom`。該測項只用這份改寫錄檔就能相符。
- 原始錄檔、原始事件及未做相容性處理的測項結果均保留。以上兩項功能只由本測試啟用。輔助播放的結果單獨列出，不計入一般雙向通過率。只對受信任、符合這個單一裝置與單執行緒配置的測試資料使用。

[逐項結果及 SHA-256](../../reports/as-relocate.json) 包含原生執行、MTKCarbon 錄製、輔助播放的讀回結果。每項是一個小端序 uint64 長度欄位及 512 位元組資料。八筆依測試順序串接，合計 4,160 位元組，三組資料逐位元組相同。整批 SHA-256 為 `a78a80b0f45731a3ed3a57be2348b46e0546d91485c7e415e97a598fa6f36b25`。參考讀回資料只在播放完成後供測試程式比對。

## 重現

先從專案根目錄建置 Vulkan 層及播放器，設定 `PVR` 為原廠安裝目錄、`DEQP` 為執行檔、`DATA` 為對應的 `vulkan/` 資料目錄、`CATALOG` 為 `tests/vk_groups.py index` 產生的目錄。指定全新的結果目錄。測試需 C++17、Vulkan 標頭、Python 3 及可執行光線查詢的驅動。

```sh
work=$(mktemp -d)
for n in 1 8; do
  python3 tests/vk_groups.py run "$CATALOG" --out "$work/run-$n" \
    --deqp "$DEQP" --data "$DATA" --pvr "$PVR" \
    --group ray_query --limit 8 --batch "$n" --keep --jobs 1
done
python3 tests/as_relocate/run.py "$work/run-8/ray_query/failure-0" \
  --pvr "$PVR" --out "$work/assisted" --normalize-empty \
  --controls "$work/run-1/ray_query"
```

`--keep` 只會保留失敗批次。若整批直接通過，請使用該次未加輔助的結果。需要單獨檢查時，將來源改成 `run-1/ray_query/failure-0` 或 `failure-1`，省略 `--controls` 和 `--normalize-empty`。檢查 `failure-4` 時保留 `--normalize-empty` 並省略 `--controls`。每次使用新的 `--out` 目錄。
