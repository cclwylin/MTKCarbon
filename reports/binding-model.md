# Vulkan 緩衝區裝置位址測試

`dEQP-VK.binding_model.buffer_device_address.set3.depth2.basessbo.load.store.single.std140.vert` 原生執行及兩種錄製均為 Pass。以下測試使用 Linux x86-64、Mesa llvmpipe（LLVM 19.1.7）、dEQP `c9056165c920332b4a208142a567b50b7fe3ed51` 及 PVRCarbonPlayer 0.17（`26.2@4801535a0756`）。

| 錄製與播放組合 | 直接播放 | 原廠播放器加位址轉換層 |
|---|---|---|
| PVRCarbon → MTKCarbon | 與原生結果相差 0 位元 | 不適用 |
| MTKCarbon → PVRCarbonPlayer | SIGSEGV | 與原生結果相差 0 位元 |
| PVRCarbon → PVRCarbonPlayer | SIGSEGV | 與原生結果相差 0 位元 |

**這一項仍列為獨立雙向播放失敗。** 兩份錄檔加上測試用 Vulkan layer 後，原廠播放器均回報 0 個錯誤、0 個警告並正常結束。原生執行、兩次錄製及三次成功播放的讀回資料均為 256 位元組。加上觀測器的 8 位元組長度欄位後，SHA-256 同為 `8969fb41a3b2a5e3e4626b7e925583dc412d5648138cc7bc603659d12e04d087`。

## 診斷

原程式對同一緩衝區呼叫 13 次 `vkGetBufferDeviceAddress`，接著更新 1,664 位元組的映射記憶體。資料包含 12 個指向同一緩衝區內部的 64 位元位址。錄製程序與播放程序的裝置基底位址不同，直接把這些數值交給著色器可能導致無效存取。以原廠工具自錄自播也出現 `Segmentation fault caught. Signal 11 (SIGSEGV)`。這項對照仍無法定位原廠播放器或驅動中的實際故障指令。

[輔助程式](../tests/bda_relocate/run.py) 從各自的錄檔檢查裝置位址查詢、映射更新及清除快取的指令，產生僅含原始基底、範圍及欄位位置的清單。[測試層](../tests/bda_relocate/relocate.cpp) 在 `vkFlushMappedMemoryRanges` 前，以當次播放查到的基底加上每個欄位的原始相對偏移。錄檔與著色器均保持原樣。兩次播放結束後才讀取參考結果進行比對。負向測試把清單第一個欄位由偏移 48 改成 0，測試層檢出無效欄位，結束碼為 3，沒有產生讀回檔。

另以原始頂點著色器驗證輸入是否實際生效。測試沿著兩個裝置位址找到巢狀欄位 `x.c[0].c[0].a[0]`，只在 MTK 錄檔的副本中將上傳資料偏移 512 的整數從 12 改成 13。位址轉換清單保持相同，重新播放後 64 個 32 位元輸出值全部由 1 變成 0，符合著色器檢查失敗時的預期結果。

另以獨立程序逐項執行 `set3.depth{1,2}.basessbo.load.store.single.std140.{comp,frag,vert}`。共 6 項，包含上述原始測項。PVRCarbon 錄製後由 MTKCarbon 直接播放，6 項均相符。反向直接播放均遇到 SIGSEGV。使用位址轉換層後，原廠播放器能播放兩套工具各自錄下的 6 份檔案，每次讀回均與對應的原生執行完全一致。深度 1 的每份錄檔轉換 3 個位址，深度 2 轉換 12 個。

## 重現

從專案根目錄執行，沿用 `tests/vk_groups.py` 的相同版本目錄。將 `CATALOG` 設為測項索引目錄、`DATA` 設為 Vulkan 資料目錄、`DEQP` 設為 `deqp-vk` 路徑、`PVR` 設為原廠安裝根目錄。需要 g++、Vulkan 標頭、Mesa llvmpipe 及已建置的 MTKCarbon。使用新的輸出目錄。

```sh
printf '%s\n' dEQP-VK.binding_model.buffer_device_address.set3.depth2.basessbo.load.store.single.std140.vert > /tmp/bda.list
python3 tests/vk_groups.py run "$CATALOG" --data "$DATA" --deqp "$DEQP" \
  --pvr "$PVR" --out /tmp/bda-control --cases /tmp/bda.list --batch 1 --keep
```

上述步驟會保留反向直接播放失敗的樣本，預期測試程序回傳非零。使用同一組樣本執行輔助驗證。

```sh
python3 tests/bda_relocate/run.py /tmp/bda-control/binding_model/failure-0 \
  --pvr "$PVR" --out /tmp/bda-assisted --check-input
cat /tmp/bda-assisted/report.json
```

此輔助程式只適用於已確認的單一緩衝區配置，其中裝置位址與完整映射位址相同。合併多項測試時，若配置重複使用，錄製器可能省略沒有變動的映射內容，輔助程式會拒絕缺少完整上傳的樣本。請使用 `--batch 1`。
