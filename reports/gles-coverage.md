# dEQP GLES 分組實測

以三份原始 dEQP 清單為母數。每個大類按下一層分組，直接掛在大類下的案例歸在大類本身。例如 `functional.compute` 算一組，`info` 的查詢也算一組。分組數不是測例數。

## 原生結果

| 模組 | 組數 | 清單案例 | 已嘗試 | 未測 | Pass | NotSupported | Fail | 警告 | 內部錯誤 | 超時 | 未完成 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dEQP-GLES2 | 45 | 19825 | 136 | 19689 | 86 | 46 | 0 | 1 | 1 | 2 | 0 |
| dEQP-GLES3 | 57 | 48300 | 62 | 48238 | 47 | 8 | 2 | 2 | 0 | 3 | 0 |
| dEQP-GLES31 | 35 | 37943 | 234 | 37709 | 232 | 2 | 0 | 0 | 0 | 0 | 0 |
| 合計 | 137 | 106068 | 432 | 105636 | 365 | 56 | 2 | 3 | 1 | 5 | 0 |

原生測試以 Mesa llvmpipe、surfaceless EGL、160×90 pbuffer、RGBA8888 D24 S8 執行。只把 QPA 的 Pass 且程序正常退出算作通過。NotSupported 另計，尺寸不足、缺少擴充或測項預設停用都可能造成此結果。超時與程序異常不算略過。

另以 256×256 重試 58 例，其中 16 例通過。multisample 組重試時指定 4× MSAA。這些重試保留原先結果，沒有併入上表的 Pass。

## 交叉錄放

| 模組 | 嘗試 | 無可比對輸出 | PVR 錄製 | MTK 錄製 | PVR → MTK 相同 | MTK → PVR 相同 | 雙向相同 | 雙向相同影像數 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dEQP-GLES2 | 31 | 25 | 31 | 6 | 6 | 6 | 6 | 41 |
| dEQP-GLES3 | 42 | 32 | 42 | 10 | 10 | 10 | 10 | 49 |
| dEQP-GLES31 | 33 | 22 | 27 | 11 | 11 | 11 | 11 | 14 |
| 合計 | 106 | 79 | 100 | 27 | 27 | 27 | 27 | 104 |

只針對 160×90 原生通過的選定案例嘗試交叉錄放。錄製欄要求產生非空檔案且應用程式測試通過，沒有用錄製成功推定可回放。使用獨立執行的原生程式讀回作為比對基準。PVR → MTK 使用 PVRCarbon 原始錄製與 MTKCarbon 播放。MTK → PVR 要求 MTK 錄製當下與原廠播放器實際執行的輸出都一致。逐位元組比較完整 RGBA8 讀回序列，其他輸出由獨立觀測器判定 SSBO、原子計數器與 RGBA32UI 的讀回大小及順序，再比對完整資料。沒有對應輸出的查詢與其他測例均不算相同。

交叉測試會停用 Mesa 的 OES/EXT draw_buffers_indexed 及 primitive_bounding_box 擴充，以避開原廠播放器不支援的狀態重設。primitive_bounding_box 和 draw_buffers_indexed 組保留原設定。compute 組另指定 GLES 3.1。同一案例的原生讀回與兩次錄製使用相同覆寫。原廠圖像播放透過 `MTK_GLES_RGBA8=1`、`MTK_GLES_D24S8=1` 選用相同格式，避免預設選中 RGB10_A2 或無深度緩衝的設定。跨組探測與 [專項測試](gles-suite.md) 有重疊，兩者不能相加。

缺少比對基準的 79 例中，73 例通過觀測執行但沒有讀回，6 例在觀測環境中未通過或未完成。雙向一致的 SSBO 共 126968 位元組，原子計數器 4 位元組，RGBA32UI 233232 位元組。影像數欄只計 RGBA8。任一方向有相同長度但內容不一致的測例共 0 例。

### 兩個方向的結果分類

| 結果 | PVR → MTK | MTK → PVR |
| --- | ---: | ---: |
| CaptureError | 6 | 6 |
| DecodeError | 2 | 0 |
| GLReplayError | 2 | 0 |
| Match | 27 | 27 |
| MissingCaptureReadback | 0 | 44 |
| MissingReplayReadback | 29 | 0 |
| RejectedReplayCall | 40 | 0 |
| Timeout | 0 | 1 |
| UnsupportedCapture | 0 | 28 |

UnsupportedCapture 表示錄製器明確拒絕操作，RejectedReplayCall 表示播放器拒絕指令或參數，DecodeError 表示解析欄位失敗。MissingCaptureReadback 和 MissingReplayReadback 表示缺少指定的讀回。CaptureError 與 ReplayError 為其他錄製或播放失敗。只有 Match 算入相同。

[分組 CSV](gles-coverage.csv) 列出各組案例總數與狀態。[明細 JSON](gles-coverage.json) 含實際測例、未通過原因、各階段結果與讀回雜湊。

## 重現

在專案目錄完成編譯後，使用 `tests/get_gles_suite.py` 解出三個原始模組，並安裝 EGL 與 GLESv2 開發套件。非 RGBA8 的原廠播放器觀測器會以 `cc` 編譯 `tests/ssbo.c`，若未安裝於系統路徑，請設定 `CPATH`、`LIBRARY_PATH` 與 `LD_LIBRARY_PATH`。以下各參數依序為 dEQP 模組目錄、原廠工具根目錄與新的工作目錄。

```sh
python3 tests/gles_coverage.py "$SUITE" "$PVR" "$WORK" --extended --jobs 2
```

預設每組選清單第一例，compute 選單次 SSBO 複製，primitive_bounding_box 選完整清除。`--extended` 另做 info、capability、compute 的全組原生檢查，並對 NotSupported 與 Fail 重試。單例原生預設 12 秒，原廠錄製程序可保留 4 GiB 虛擬位址空間供稀疏檔案映射，常駐記憶體超過 768 MiB 時中止。延伸原生以各子樹為單位批次執行，時限至少 240 秒。批次不完整則改以單例重試。交叉測試每個程序 10 秒。可用 `--timeout` 與 `--cross-timeout` 調整。在同一工作目錄重跑會沿用已完成紀錄，改變環境或預算時應換新目錄。

使用 `--all` 選全部葉節點，搭配 `--prefix dEQP-GLES31.functional.compute` 可限縮到單一子樹。`--shard 0/8` 到 `--shard 7/8` 可分八個工作目錄執行。`--stage native` 只做原生，`--stage cross` 只針對既有原生通過項目交叉測試。報告統計該工作目錄全部已存測例，包含未完成的分批作業。
