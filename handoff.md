# MTKCarbon 交接紀錄

**目前階段為 dEQP 全量雙向錄放，仍在進行。** 先核對本機四份摘要及暫停記號。完成 dEQP 並處理差異後，再跑 benchmark 與 Sascha 90。

## 本輪修正與驗證

[8f8297c](https://github.com/cclwylin/MTKCarbon/commit/8f8297cd2338362d775b670d2d058bd4d94d64bc) 修正 GLES3 的 `draw_buffers_indexed`。首個失敗案例是 `dEQP-GLES3.functional.draw_buffers_indexed.overwrite_common.common_enable_buffer_enable`。原廠錄檔中的 `glEnableiOES` 在 MTK 播放時停在 `0x0200032c`。反向錄製也會漏掉各繪圖緩衝區的混色與遮罩設定。

| 獨立重測 | 原廠錄 → MTK 播 | MTK 錄 → 原廠播 | 雙向相同 |
| --- | ---: | ---: | ---: |
| 修正前 `3e59dc8` | 0/76 | 42/76 | 0/76 |
| 修正後 `8f8297c` | 76/76 | 76/76 | 76/76 |

每個方向核對 302 次讀回，共 13,107,200 bytes。76 例的原生參考雜湊在修正前後一致。另通過 151 項單元測試及 `bash tests/trim_gles.c` 的整幀與單次繪製裁切比對。詳見[逐例資料](reports/gles-draw-buffers-indexed.json.gz)及[重測指令](docs/TESTING.md#gles3-各繪圖緩衝區的混色與色彩遮罩)。

在 Vulkan 原生篩選中，啟用 Gallium trace 時，`max_size_sparse` 收到 SIGSEGV，四種稀疏緩衝區繫結案例則收到 SIGBUS。針對這些案例，原生篩選改用既有的 QPA 計時上界，保留原本的 Pass 或 Fail 判定。單例重測皆通過，觀測器未取得讀回。詳見[最大稀疏緩衝區](reports/vk-max-size-sparse.json)和[稀疏繫結對照](reports/vk-sparse-buffer-creation.json)。

## 全量進度

以下是 **2026-12-20T20:40:31Z** 的快照。這台機器重新建立清單與批次，原有交接快照的 30,966 例雙向成功及本次獨立重測的 76 例均不累加。GLES 前 64 筆交叉紀錄來自修正前的建置，每筆保有建置識別碼。

| API | 原生已處理 / 符合條件 | 原生 Pass | 原生 Fail | 交叉已查 | 雙向相同 | 無可比讀回 | Pass 待驗 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Vulkan | 69,806 / 3,163,559 | 3,926 | 1 | 1,467 | 1,433 | 34 | 2,459 |
| GLES | 3,941 / 100,708 | 3,279 | 87 | 247 | 225 | 22 | 3,032 |
| 合計 | 73,747 / 3,264,267 | 7,205 | 88 | 1,714 | 1,658 | 56 | 5,491 |

GLES 3.1 的 `functional.compute` 已查完 195 例，其中 194 例雙向相同，`basic.empty` 沒有可比對的讀回。這些案例已列入上表。

原生 Pass 才進入交叉錄放。兩方向各自建立 `.pvrcbn`，將實際讀回和原生結果逐位元比對。影像包含 alpha 和浮點原始位元，另核對讀回數量、長度、順序與適用的矩形範圍。無參考值、單向相同、未完成及驅動計時測項都不算雙向成功。原生 Fail 與錄放錯誤分開處理。

## 如何續跑

本輪使用 Debian 13 x86-64、Python 3.12、Vulkan headers 與 registry 1.4.309、Mesa 25.0.7 lavapipe / llvmpipe、PVRCarbon 0.17（26.2@4801535a0756）。使用單一 Vulkan ICD，`LP_NUM_THREADS=1`、`OMP_NUM_THREADS=1`。

- Vulkan 使用 VK-GL-CTS `c9056165c920332b4a208142a567b50b7fe3ed51`。Mesa CI 的 `mesa/mesa/debian/x86_64_test-vk` 圖層 SHA-256 為 `462b32de9addec4e0f83b6bffbf38ecb09e833ab3f14fe5f9b15748f7b338afc`。使用 `deqp-vk-main/external/vulkancts/modules/vulkan/` 下的 `deqp-vk` 與同版 `vulkan/` 資源。
- GLES 使用 `5a753600d05655bbd0284675ef50f7ed062106a7`。新機可用 `python3 tests/get_gles_suite.py "$GLES_SUITE"` 取得並驗證三個模組。
- 在本輪的雲端工作區，可用下列指令檢查進度。環境設定檔與批次目錄保存在該機器，GitHub 只收錄原始碼、測試和選定的比對資料。

```bash
cd /workspace/MTKCarbon
source /workspace/mtk-env.sh
python3 tests/progress.py --scratch "$WORK"
if test -f "$MTK_DEQP_PAUSE"; then cat "$MTK_DEQP_PAUSE"; fi
```

`$WORK` 為 `/workspace/deqp-run`。四個目錄是 `fullvk`、`fullvk-cross`、`fullgles`、`fullgles-cross`。同一環境的工作全數停止且無待修項目時，可執行 `bash "$WORK/continue.sh"` 續跑。若有新差異，先保存原始批次，依[重測流程](docs/TESTING.md#修復後再進入下一輪)單獨重現、修正並核對原始參考資料，再將暫停記號歸檔。這次獨立重測保留於 `indexed-before` 與 `indexed-fixed`。

新機請依[建置說明](README.md#建置與使用)和[全量流程](docs/TESTING.md#全量-deqp-執行)建立新目錄，四個工作共用 `export MTK_DEQP_PAUSE="$WORK/repair-request.json"`。舊版 `repair_status.py` 和 `regression_phase.py` 會核對特定的 3,025 筆 Vulkan API 歷史案例。新目錄尚未涵蓋這些案例時會回報 `incomplete checkpoint set`，不可拿歷史資料補入新進度。

## 原始碼導覽

| 要追查的流程 | 起點與資料流 |
| --- | --- |
| 指令與設定 | [MTKCarbon](MTKCarbon) 的 `record`、`inspect`、`play` 負責選擇模式與輸出結果。`auto` 依程式名及指令特徵判斷。一般 Vulkan 應用可明確指定 `--profile full`。 |
| 錄檔格式 | [bundle.py](bundle.py) 讀取 ZIP 內的 calls 部分。[reader.py](reader.py) 解析中繼資料和區塊，[writer.py](writer.py) 提供共用寫入函式。`inspect --calls` 僅列出候選指令，詳見[格式筆記](docs/FORMAT.md)。 |
| Vulkan | [full.py](full.py) 啟用錄製層並封裝事件。[full_stream.py](full_stream.py) 合併各執行緒指令及外部資料，交給 `native/mtk-full` 重播。[Makefile](Makefile) 以 `vk.xml`、`native/opcodes.json` 和兩支 `gen_*.py` 產生 C++，修改編解碼器時要改產生器或標頭檔。 |
| 讀回與專用模式 | `tests/rgba` 和 `tests/aster_readback` 在執行時負責畫面與離屏緩衝區讀回。另有 `transfer`、`clear`、`compute`、`triangle` 等專用模式，只重建特定工作負載。 |
| EGL / GLES | [native/gles_layer.cpp](native/gles_layer.cpp) 攔截並轉送呼叫，[gles_record.py](gles_record.py) 封裝事件，[gles_play.py](gles_play.py) 透過 ctypes 在本機 EGL 重建物件和執行指令。 |
| 轉檔與裁切 | [trim.py](trim.py) 協調 GFXReconstruct、[rdc_live.py](rdc_live.py) 與 [gles_trim.py](gles_trim.py)。不同輸入與限制見[裁切說明](docs/TRIM.md)。 |
| 測試 | `examples/` 有六份小型錄檔。`tests/*_all.py` 執行原生篩選，`tests/*_all_cross.py` 讀取原生 Pass 並交叉錄放。`reports/` 保留部分已完成實驗的證據。 |
