# Vulkan 光線查詢的位址重定位

這裡只檢查 `dEQP-VK.ray_query.acceleration_structures.dynamic_indexing.sparse_binding_structures.dynamic_indexing`。測試環境為 Linux x86-64、Mesa llvmpipe（LLVM 19.1.7）及 PVRCarbonPlayer 0.17，組建 `26.2@4801535a0756`。

原生執行與兩種錄製均為 Pass。原廠錄檔中，第 15564 號指令（從 0 起算）用 `vkCmdUpdateBuffer` 上傳 4,000 位元組，內含 500 個加速結構的 64 位元裝置位址。這批位址必須換成播放程序實際取得的值。MTKCarbon 對這個上傳指令套用位址轉換後，能播放原廠錄檔的 21,611 筆記錄。讀回的 512 位元組與原生執行及原廠錄製時逐位元組一致。連同觀測器的 8 位元組長度欄位，SHA-256 為 `955400e32b742c424f7eb8fda7837560eb85686e0111a58b515ad25304dc7f29`。

## 原廠自錄自播對照

對同一份原廠錄檔直接執行下列命令，沒有載入 MTKCarbon 播放器或觀測層。原廠錄檔 SHA-256 為 `f774e9715a2a9d14b534acabd4c14fabd5cc2f4268ac0c760de7ee48599db317`。不同執行程序產生的檔案包含不同裝置位址，整檔雜湊僅用於識別本次樣本。

```sh
PVRCarbonPlayer --offscreen pvr.pvrcbn
```

播放器在輸出驅動資訊後停止，Shell 結束碼為 139。日誌末段如下。

```text
PVRCarbon|INFORMATION:  Recorded deviceName 'llvmpipe (LLVM 19.1.7, 256 bits)', Playback deviceName 'llvmpipe (LLVM 19.1.7, 256 bits)'
PVRCarbon|INFORMATION:  Recorded deviceID '0', Playback deviceID '0'
PVRCarbon|INFORMATION:  Recorded deviceType 'VK_PHYSICAL_DEVICE_TYPE_CPU', Playback deviceType 'VK_PHYSICAL_DEVICE_TYPE_CPU'
PVRCarbon|INFORMATION:  Recorded driverVersion '0.0.1 (0x1)', Playback driverVersion '0.0.1 (0x1)'
PVRCarbon|PVRCarbon v0.17 (26.2@4801535a0756)
PVRCarbon|Segmentation fault caught. Signal 11 (SIGSEGV)
```

原廠播放器播放 MTKCarbon 錄檔時也發生 SIGSEGV。加上 `--disable-capture-replay` 重新檢查兩份錄檔，結果相同。這些對照無法判定原廠播放器與驅動之間的確切故障位置，此項不能計入雙向通過。
