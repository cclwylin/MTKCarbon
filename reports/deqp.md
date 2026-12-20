# Vulkan dEQP 緩衝區逐位元組驗證

實跑 VK-GL-CTS `c9056165c920332b4a208142a567b50b7fe3ed51` 的 `deqp-vk`，使用 Linux x86-64、Mesa lavapipe（LLVM 19.1.7）和 PVRCarbon 2026 R2。兩個方向分別錄製，每次執行皆確認 QPA 內只有一個通過的指定測項。

| 測項 | PVRCarbon 錄、MTKCarbon 播 | MTKCarbon 錄、PVRCarbon 播 | 每方向目的緩衝區總位元組 |
| --- | ---: | ---: | ---: |
| [填值與更新](deqp-fill.json) | 72/72 | 72/72 | 18,504 |
| [來源與目的偏移排列](deqp-copy.json) | 64/64 | 64/64 | 8,192 |
| [整段、部分及多區域複製](deqp-regions.json) | 16/16 | 16/16 | 49,920 |
| 合計 | 152/152 | 152/152 | 76,616 |

304 次回放與預期值的差異均為 0 位元組。預期值依 [vktApiFillBufferTests.cpp](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/api/vktApiFillBufferTests.cpp) 以及 [vktApiCopyBufferToBufferTests.cpp](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/api/vktApiCopyBufferToBufferTests.cpp) 計算，包含目的緩衝區中應維持不變的位元組。原廠播放器透過 `tests/observe` 讀回最後建立且大小相符的目的緩衝區。MTKCarbon 播放複製測項時也檢查來源緩衝區。

本次共新增 80 個複製測項。`buffer_to_buffer_with_offset` 測試來源及目的各 0 至 7 的全部組合，每次複製八個區域。`core` 和 `dedicated_allocation` 的 `buffer_to_buffer` 各測八例，涵蓋未對齊長度與最大 8192 位元組的緩衝區。初測 `partial` 時發現零個佇列家族索引仍可能帶有非空指標及零長度欄位，並且暫存緩衝區在使用前被銷毀後，代號可能再次配發。修正解析後重驗先前 136 份原廠錄檔，皆通過。

在相同驅動直接跑完整 `api.fill_and_update_buffer.*` 得到 114 例中通過 72 例，另外 24 例需要獨立傳輸佇列，18 例需要 `VK_KHR_device_address_commands`，均為 dEQP 的 NotSupported，不列入雙向結果。以上驗證範圍未涵蓋 `copy_commands2`、影像複製或完整 Vulkan CTS。

## 重現

將 `VK_DRIVER_FILES` 指向 lavapipe ICD，`PVR` 指向原廠工具安裝根目錄，`DEQP` 指向上述版本的執行檔。保留同層的 `vulkan` 資料目錄。輸出路徑須使用新目錄。

```sh
make
make -C tests/observe
python3 tests/deqp_wire.py
LP_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 tests/deqp.py results --deqp "$DEQP" --pvr "$PVR"
```

可用 `--group fill`、`--group copy`、`--group regions` 分別重跑三組。各次測試保留錄檔、QPA、執行日誌和回讀內容，並在輸出目錄寫入 `report.json`。
