# dEQP-VK 原生支援範圍抽測

在 Mesa lavapipe 上檢查 55 個頂層群組。從 3,229,764 個測項中選出 44,789 個不同名稱，取得 24,506 筆完整 QPA 結果。其中 6,787 個測項通過，分布在 42 個群組。有 7 個群組的所有測項都取得完整結果。

本輪直接執行 dEQP-VK，未啟用錄製、播放或讀回觀測層。原生 Pass 只表示該程式在此環境回報通過。是否有可讀回的輸出、錄放能否逐位元重現，需另行驗證。

## 結果

- `Fail` 15 個
- `Interrupted` 100 個
- `NotReached` 20,183 個
- `NotSupported` 17,704 個
- `Pass` 6,787 個

原生程式明確回報 Fail 的群組為 `conditional_rendering` 6 個、`pipeline` 1 個、`renderpasses` 2 個、`sparse_resources` 6 個。

本輪各批程序的結束狀態為 `exit -11` 2 批、`exit -25` 12 批、`exit 0` 117 批、`exit 1` 1 批、`timeout` 88 批。

此輪尚未觀察到通過測項的群組包括 `cooperative_vector`、`data_graph`、`depth`、`drm_format_modifiers`、`fragment_shader_interlock`、`fragment_shading_barycentric`、`fragment_shading_rate`、`image_processing`、`postmortem`、`protected_memory`、`shader_abort`、`tensor`、`video`。抽測無法判定未執行的測項是否支援。

| 群組 | 目錄 | 選取 | Pass | Fail | NotSupported | 其他完整結果 | 中斷 | 無開始標記 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| api | 268,164 | 1,000 | 16 | 0 | 58 | 0 | 3 | 923 |
| binding_model | 152,559 | 1,000 | 30 | 0 | 13 | 0 | 4 | 953 |
| clipping | 308 | 308 | 307 | 0 | 0 | 0 | 1 | 0 |
| compute | 68,064 | 1,000 | 33 | 0 | 967 | 0 | 0 | 0 |
| conditional_rendering | 1,059 | 1,000 | 504 | 6 | 489 | 0 | 1 | 0 |
| cooperative_vector | 53,562 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| data_graph | 12,632 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| depth | 8 | 8 | 0 | 0 | 8 | 0 | 0 | 0 |
| descriptor_indexing | 191 | 191 | 13 | 0 | 0 | 0 | 3 | 175 |
| device_group | 21 | 21 | 6 | 0 | 15 | 0 | 0 | 0 |
| dgc | 4,743 | 1,000 | 234 | 0 | 65 | 0 | 4 | 697 |
| draw | 29,919 | 1,000 | 386 | 0 | 110 | 0 | 2 | 502 |
| drm_format_modifiers | 1,572 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| dynamic_state | 671 | 671 | 515 | 0 | 155 | 0 | 1 | 0 |
| fragment_operations | 151 | 151 | 111 | 0 | 40 | 0 | 0 | 0 |
| fragment_shader_interlock | 576 | 576 | 0 | 0 | 576 | 0 | 0 | 0 |
| fragment_shading_barycentric | 20,991 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| fragment_shading_rate | 110,923 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| geometry | 200 | 200 | 191 | 0 | 8 | 0 | 1 | 0 |
| glsl | 27,771 | 1,000 | 77 | 0 | 16 | 0 | 3 | 904 |
| graphicsfuzz | 757 | 757 | 214 | 0 | 0 | 0 | 4 | 539 |
| image | 112,270 | 1,000 | 214 | 0 | 207 | 0 | 4 | 575 |
| image_processing | 1,211 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| imageless_framebuffer | 14 | 14 | 7 | 0 | 7 | 0 | 0 | 0 |
| info | 23 | 23 | 21 | 0 | 1 | 0 | 1 | 0 |
| memory | 6,402 | 1,000 | 43 | 0 | 11 | 0 | 6 | 940 |
| memory_model | 18,284 | 1,000 | 23 | 0 | 58 | 0 | 3 | 916 |
| mesh_shader | 28,068 | 1,000 | 146 | 0 | 132 | 0 | 3 | 719 |
| multiview | 838 | 838 | 698 | 0 | 0 | 0 | 2 | 138 |
| pipeline | 1,177,445 | 1,000 | 58 | 1 | 57 | 0 | 2 | 882 |
| postmortem | 23 | 23 | 0 | 0 | 23 | 0 | 0 | 0 |
| protected_memory | 6,000 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| query_pool | 19,552 | 1,000 | 620 | 0 | 97 | 0 | 1 | 282 |
| rasterization | 15,019 | 1,000 | 38 | 0 | 962 | 0 | 0 | 0 |
| ray_query | 49,447 | 1,000 | 26 | 0 | 8 | 0 | 4 | 962 |
| ray_tracing_pipeline | 22,711 | 1,000 | 24 | 0 | 16 | 0 | 5 | 955 |
| reconvergence | 6,253 | 1,000 | 23 | 0 | 0 | 0 | 4 | 973 |
| renderpasses | 80,572 | 1,000 | 222 | 2 | 268 | 0 | 3 | 505 |
| robustness | 98,453 | 1,000 | 68 | 0 | 50 | 0 | 4 | 878 |
| shader_abort | 8 | 8 | 0 | 0 | 8 | 0 | 0 | 0 |
| shader_object | 244,008 | 1,000 | 223 | 0 | 386 | 0 | 2 | 389 |
| sparse_resources | 19,402 | 1,000 | 85 | 6 | 343 | 0 | 4 | 562 |
| spirv_assembly | 70,522 | 1,000 | 81 | 0 | 102 | 0 | 3 | 814 |
| ssbo | 12,225 | 1,000 | 84 | 0 | 0 | 0 | 4 | 912 |
| subgroups | 48,705 | 1,000 | 15 | 0 | 10 | 0 | 4 | 971 |
| synchronization | 64,660 | 1,000 | 41 | 0 | 553 | 0 | 1 | 405 |
| synchronization2 | 81,412 | 1,000 | 225 | 0 | 773 | 0 | 2 | 0 |
| tensor | 3,085 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| tessellation | 1,114 | 1,000 | 84 | 0 | 0 | 0 | 4 | 912 |
| texture | 25,669 | 1,000 | 41 | 0 | 108 | 0 | 3 | 848 |
| transform_feedback | 133,719 | 1,000 | 863 | 0 | 137 | 0 | 0 | 0 |
| ubo | 13,240 | 1,000 | 34 | 0 | 10 | 0 | 4 | 952 |
| video | 9,519 | 1,000 | 0 | 0 | 1,000 | 0 | 0 | 0 |
| wsi | 36,889 | 1,000 | 1 | 0 | 999 | 0 | 0 | 0 |
| ycbcr | 68,160 | 1,000 | 142 | 0 | 858 | 0 | 0 | 0 |

## 判讀與重現

每組至多選取 1,000 個案例。依原始目錄順序等分後取每一段的中點，不足 1,000 個則全部選入。先取每 32 個中的第一個，再取剩餘索引為 5 倍數的案例，第三批送入其餘案例。每批分別限時 8、9、10 秒。若首批中斷，另從 memory、api、ray_tracing_pipeline 尚未進入的分支各試一批，限時 7 秒。另從五組的描述集複製、紋理過濾、同步和記憶體屏障等分支各選至多 6 個案例，限時 5 秒。最後從各組仍未進入的案例中均勻選至多 48 個再試，排除名稱含 `.allocation.random.` 的測項，每批限時 6 秒。對已通過至少 100 個測項的群組，再從未進入的測項中均勻取至多 256 個，限時 10 秒。

本輪限制在兩個 CPU 核心上，`LP_NUM_THREADS=1`。每個程序的虛擬記憶體上限為 4 GiB，單檔上限為 64 MiB，關閉 core dump、影像及著色器原始碼日誌。`Interrupted` 表示 QPA 有開始標記但缺少完整結果，`NotReached` 表示 QPA 無開始標記。兩者都不計為 Pass、Fail 或 NotSupported。逾時與資源限制會影響實際完成的數量。

[完整清單 CSV.gz](vk-screen.csv.gz) 每個選取的名稱只有一列。`index_0` 為群組內由零起算的索引，`batch_0` 為最後送入的批次。`native` 是個別案例狀態，`batch_exit` 是該程序的結束原因。若某批在後續案例逾時，先前已取得完整結果的案例仍保留。`exit -25` 表示 Linux 的 SIGXFSZ 檔案大小限制，`exit -11` 表示程序收到 SIGSEGV。

dEQP 修訂版 `c9056165c920332b4a208142a567b50b7fe3ed51`，可執行檔 SHA-256 為 `12decdc8663efc1a9e42a18b7b6ef9df42d5711c3d183ddbc37dc110f6906da0`。使用 Linux、Python 3、util-linux 的 prlimit 與相符的 vulkan 資料目錄。將 `VK_DRIVER_FILES` 指向 lavapipe ICD，`DEQP` 設為 deqp-vk 的絕對路徑，`DATA` 設為其 vulkan 目錄的絕對路徑。建議使用新的輸出目錄。

```bash
mkdir vk-list
ln -s "$DATA" vk-list/vulkan
(cd vk-list && "$DEQP" --deqp-runmode=stdout-caselist --deqp-log-filename=full.qpa | gzip > vk-full.txt.gz)
python3 tests/vk_groups.py index catalog --listing vk-list/vk-full.txt.gz
python3 tests/vk_screen.py catalog --deqp "$DEQP" --data "$DATA" --out screen
```
