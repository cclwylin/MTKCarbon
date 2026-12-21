# PVRCarbon 2026 R2 的 .pvrcbn 格式筆記

本文整理 MTKCarbon 對 **0.17、Linux x86-64、小端序、Vulkan** 樣本的逆向分析。原廠錄檔來自 PVRCarbon Recorder 26.2@4801535a0756 與 Mesa 25.0.7 lavapipe。我們以控制實驗改動單一參數，對照原廠文字匯出，再分別錄製與交叉播放，核對緩衝區或影像。這些結果限於實測的呼叫形狀，不能視為原廠公開規格，也不能推論其他版本與平台的記錄格式。EGL 和 GLES 另列實測布局。

閱讀時請區分三種用途。獨立的 `full` 錄製層擷取 Vulkan 呼叫，`full` 或 `offscreen` 播放器直接執行錄檔。專用的 `transfer`、`triangle` 等模式則取出指定工作負載需要的資料，重建較小的命令序列。早期的 `sascha`、`snl` 原始碼輔助實驗會重新執行應用程式，限制另列於下。

## 容器

* 原生副檔名為 `.pvrcbn`。工具依內容辨識，可接受改名為 `.pvrc` 的同格式檔案。未驗證另一種獨立的 `.pvrc` 規格。
* ZIP 內有 `0.calls.pvrcbn.part`，大型錄檔也會有 `0.data.pvrcbn.part`。本版觀察到 method 0、8 和 93。預設的 method 93 是可定位的 Zstandard 串流，結尾有 seek table。讀取時還要處理 ZIP64 local extra、CRC 和解壓長度。MTK 的 `full`、`renderheadless` 預設以 [capture_zip.py](../capture_zip.py) 寫入 method 93。每 4 MiB 啟動一個獨立的 Zstandard level 3 串流，餘段之後加一個空 frame 和不含逐幀校驗碼的 seek table。各成員保留整體 CRC32。可用 `--compression deflate` 改寫 method 8。其他模式維持原壓縮方式。
* 原始 calls part 開頭為 `50 56 52 54 2e 53 4c 45 ff 00 01 00`。前八個 bytes 是 ASCII `PVRT.SLE`。後四個 bytes 的逐位意義尚未確認。
* offset 12 起為四位元組 TLV 標頭，最低 8 bits 是標籤，高 24 bits 是 payload 長度。主執行緒 calls 的最外層標籤為 1，工作執行緒為 2。offset 16 後為巢狀 TLV，字串依長度儲存。外層長度含最後的對齊填充。記錄區起點為 `16 + (u32le(part,12) >> 8)`。
* 子標籤 1 含版本與 build，2 是系統資訊，3 是錄製設定，5 是 ABI 寬度描述，6 含執行緒 ID，7 含程序名稱和路徑等。巢狀子欄位依父標籤解讀。專用寫入器使用合成的 handle。`full` 則沿用錄製時的物件代號，寫入錄製時第一個實體裝置的擴充清單、屬性、記憶體配置、功能及佇列族群資訊，build 為 MTKCarbon，程序與輸出檔名只保留基本名稱，不寫入完整路徑或命令列。設定記錄實際壓縮方式、幀邊界、映射快照比對模式與對齊策略。
* 每個 calls 區塊為 `u32le payloadBytes` 後接該長度的資料。可有多個區塊。SNL 的 2 MiB 分界可能切在參數內，須先去掉各長度欄位再串接。不能把區塊當成 frame。呼叫沒有通用的逐筆長度欄位。
* `inspect --calls` 在已辨識的 begin/end 之間搜尋特定特徵，只提供候選指令及 part 內偏移。內嵌資料可能誤中，跨區塊或跨執行緒也可能漏報。實際解碼請參考各個 profile。

## 從檔頭找到第一筆裝置呼叫

以下偏移都以**移除區塊長度並串接後**的資料為準。可對照 [full_stream.py](../full_stream.py) 的 `_manifest_end` 與 `_initialization`。

1. 若開頭是 `0x04020007`，先讀取版本標記 126 和 Vulkan instance 版本。部分原廠檔還包含擴充清單（標記 104）及 layer 清單（121），末尾有 0。`full` 寫入載入器版本、全域 instance 擴充清單，以及本次明確啟用的 MTK 層描述。早期精簡版本只寫 opcode、126、版本與 0。清單會隨啟用的觀測層改變，不能固定跳過同一長度。
2. `vkCreateInstance`（`0x04000000`）的應用程式資訊可省略。解析字串與擴充名稱後，依序為 allocator 指標、輸出指標、`VkResult` 和 instance handle。緊接的 `0x04020000` 內部記錄，在 +4、+12、+20 依序放 instance、實體裝置數量與第一個實體裝置，皆為 u64。
3. 目前只處理單一實體裝置。讀取器以同一個 instance 核對 `vkEnumeratePhysicalDevices`，用列舉得到的實體裝置定位 `vkCreateDevice`（`0x0400000b`），並檢查對齊、輸入指標及結構類型。中間有一段最多搜尋 1 MiB 的裝置能力資料，沒有逐欄還原所有查詢。寫入器透過下層驅動查詢裝置能力，依 API 版本、可用的 `*2` 函式和已驗證的擴充建立 `pNext` 鏈。若只有 1.0 核心介面，改用基礎結構。選用 `--align-buffers` 時，原始裝置描述不變，應用程式查詢到的 texel、uniform、storage buffer 偏移對齊下限取原值與 256 bytes 的較大者。
4. 播放器在本機建立 headless instance，從建立邏輯裝置開始重播。傳給 `native/mtk-full` 的暫存檔以 `<QQI` 存放錄製時的 instance、實體裝置與 API 版本。這 20 bytes 是 MTKCarbon 內部介面，原始 calls part 沒有這段前綴。

## 測得的呼叫配置

下列大小包含 4-byte opcode。控制樣本的 64-bit 整數、handle 和 pointer 依序寫入，允許從 4-byte 邊界開始。指向陣列的非空 pointer 後常見 u64 元素數，再接陣列本體。有些固定長度陣列也有數量欄位。不可直接 memcpy 本機 Vk 結構。回放必須建立新物件。

[原生寫入器](../native/gen_full.py) 和 [讀取器](../native/gen_player.py) 共同參照 Vulkan 的 `vk.xml` 取得結構欄位順序與型別。Carbon 特有的欄位仍須個別處理。一般輸入指標以 u64 區分空值與非空值，精簡模式可用 `0x10000` 表示非空。`full` 對一般參數指標按 4 KiB 頁面分配錄檔內的編號，保留頁內偏移及同一地址的重複引用。可變長度的二進位資料有 u64 位元組數，內容後補齊至 4-byte 邊界。輸出參數在原參數位置先寫指標標記，回傳值之後才寫實際輸出。一般 handle、映射指標與裝置位址有不同的查找方式。

下表也收錄專用模式或索引器辨識的指令。例如 `vkCmdUpdateBuffer` 可由 `transfer` 解析。`full` 實際使用的名稱與數值見 [opcodes.json](../native/opcodes.json)，其中包含只讀取或略過的查詢。

| opcode | 意義 | 已核對的形狀 |
|---|---|---|
| 0x04020000 | 實體裝置描述 | 含裝置、擴充、properties、memory、features、queue family。省略它時原廠 Player 無法對應實體裝置 |
| 0x24000032 | vkCreateBuffer | 測試形狀 100 bytes，+36 為大小，+84 為輸出 handle |
| 0x04020001 / 0x04020002 | image / buffer 記憶體需求 | 一般 60 bytes。+56 為 128 時，+60 是 u64 筆數 N，總長 72 + 60 × N bytes |
| 0x24000015 | vkAllocateMemory | 一般 80 bytes，帶 dedicated allocation 的測例多 28 bytes |
| 0x04000017 | vkMapMemory | 60 bytes，+12 memory，+20 offset，+28 size，+52 映射位址 |
| 0x0400001d | vkBindBufferMemory | 40 bytes，+12 buffer，+20 memory，+28 綁定位移 |
| 0x0400005a / 0x0400005b | vkBeginCommandBuffer / vkEndCommandBuffer | 無繼承結構的測例為 48 / 16 bytes |
| 0x0400006a | vkCmdDraw | commandBuffer u64，四個 u32，共 28 bytes |
| 0x0400006b | vkCmdDrawIndexed | commandBuffer u64，indexCount、instanceCount、firstIndex、signed vertexOffset、firstInstance，共 32 bytes |
| 0x0400006c / 0x0400006d | 間接繪圖 | commandBuffer、buffer、offset 各 u64，drawCount、stride 各 u32 |
| 0x0400006e | vkCmdDispatch | commandBuffer u64，三個 u32，共 24 bytes |
| 0x0400006f | vkCmdDispatchIndirect | commandBuffer、buffer、offset 各 u64 |
| 0x04000176 / 0x04000183 | vkGetBufferDeviceAddress / KHR | 空 pNext 的樣本共 48 bytes，+32 為 buffer，+40 為回傳位址 |
| 0x040001a2 | vkGetAccelerationStructureDeviceAddressKHR | 空 pNext 時 +32 為加速結構 handle，+40 為回傳位址 |
| 0x04000084 | vkCmdPushConstants | +24 offset，+28 size，+32 指標，+40 u64 長度，+48 起為資料 |
| 0x0400019a | vkCmdTraceRaysKHR | +12 起四組 32 bytes 的 SBT 參數，+140 起是 width、height、depth 各 u32 |
| 0x04000242 | vkCmdDrawMeshTasksEXT | +12 起是三個 u32 groupCount |
| 0x0400003b | vkCreateShaderModule | +36 為 byte 數，+52 為 u32 個數，+60 起是 SPIR-V |
| 0x04000041 | vkCreateGraphicsPipelines | 管線陣列與巢狀狀態長度可變。單一 triangle 的重建方式見 triangle_writer.py |
| 0x04000085 | vkCmdBeginRenderPass | 本次 +56、+60 為範圍寬高，+64 是 clearValueCount，+84 起為 clear values |
| 0x04000070 | vkCmdCopyBuffer | +28 regionCount，+40 u64 陣列長度，+48 起每筆三個 u64 |
| 0x04000075 | vkCmdUpdateBuffer | +28 dataSize，+36 pointer，+44 u64 長度，+52 起為 bytes |
| 0x04000076 | vkCmdFillBuffer | 40 bytes，詳見下節 |
| 0x04000077 | vkCmdClearColorImage | +12 image，+20 layout，+32 起為 16-byte union，之後是 subresource ranges |
| 0x0400007a | vkCmdResolveImage | +12、+24 是來源和目標影像，+20、+32 是 layout，+36 是 regionCount，+40 是指標，+48 是 u64 陣列長度，+56 起每筆 VkImageResolve 有 68 bytes |
| 0x040001f0–0x040001f4 | vkCmdBlitImage2、vkCmdCopyBuffer2、vkCmdCopyBufferToImage2、vkCmdCopyImage2、vkCmdCopyImageToBuffer2 | 依序對應五種呼叫，commandBuffer 後接各自的資訊結構指標、結構與區域陣列 |
| 0x040001f8 | vkCmdResolveImage2 | commandBuffer 後接 VkResolveImageInfo2 的指標與資料 |
| 0x040002ae、0x040002b0 | vkCmdPushConstants2、vkCmdPushDescriptorSet2 | 分別驗證常數位元組與 descriptor writes |
| 0x04000109、0x0400010b、0x040002b1 | vkCreateDescriptorUpdateTemplate、vkDestroyDescriptorUpdateTemplate、vkCmdPushDescriptorSetWithTemplate | 目前僅驗證計算管線、set 0、binding 0、兩個連續 storage buffers。pData 標記後的四個 u32 為 2、0、7、2，再接兩個 VkDescriptorBufferInfo |
| 0x04000012 | vkQueueSubmit | 單一 VkSubmitInfo、單一指令緩衝區、無 semaphore 時為 116 bytes |
| 0x0400009d | vkQueuePresentKHR | vkmark 單一 swapchain、等待一個 semaphore 的形狀見 clear_writer.py |

解析時保留完整的 32-bit opcode。`vkCreateBuffer`、`vkAllocateMemory`、`vkCreateAccelerationStructureKHR`、`vkCreateRayTracingPipelinesKHR` 在已知輸出後還有 8 bytes，寫入器填 0，語義未確認。高位值相同不足以推斷這段尾碼。上表只列已見形狀。未實作任意 pNext 鏈、多裝置、跨 queue 同步或完整 opcode 字典。原廠匯出的 UID 可能跳號，還有內部資訊和映射資料記錄。

## 可驗證的位移實驗

在 VK-GL-CTS 的 `api/vktApiFillBufferTests.cpp`，比較 `suballocation.fill_buffer_first_one` 及 `suballocation.fill_buffer_second_one`。兩者寫入值皆為 `0x03020100`，大小皆為 4。第二個測項的 dstOffset 從 0 變成 4，對應下表的 +20。指標和 handle 每次執行可能不同。

| 相對位置 | 型別 | 欄位 |
|---:|---|---|
| 0 | u32 | 0x04000076 |
| 4 | u64 | commandBuffer |
| 12 | u64 | dstBuffer |
| 20 | u64 | dstOffset |
| 28 | u64 | size |
| 36 | u32 | data |

Python 可用 `struct.unpack_from('<IQQQQI', part, offset)` 核對。VK_WHOLE_SIZE 的測試使用全 1 的 u64，從指定位置到 buffer 尾端取完整的 4 bytes 倍數。257-byte buffer 從 4 開始填值只改寫 252 bytes，保留最後 1 byte。

### dEQP 的兩個解析陷阱

* `VK_SHARING_MODE_EXCLUSIVE` 下，`pQueueFamilyIndices` 可能為非空，後面仍跟著 u64 的 0。實測即使 `queueFamilyIndexCount` 為 1 也有這種形狀。`native/unpack.hpp` 的 `read_families` 在此情況消耗完整 16 bytes。若只讀 8 bytes，後方 allocator、回傳值與 handle 全都會錯位。
* `vkDestroyBuffer` 後，同一個數值可被新 buffer 重新使用。解碼時要按建立、銷毀、綁定與提交的順序判定資源所屬。複製資料以每個區域的 `srcOffset`、`dstOffset`、`size` 為準，不能套用填值的 4-byte 限制。

[緩衝區測試](../reports/deqp.md) 以 72 個填值或更新、64 個偏移組合及 16 個複製測項核對兩個方向，包含應維持不變的目的緩衝區位元組。[最小控制測試](../tests/deqp_wire.py) 可單獨檢查空陣列和 handle 再利用。

## 映射資料及大型附件

0x04020003 的 +4 是映射指標，+12 是相對位移，+20 是資料長度，皆為 u64。一般在 +28 內嵌資料，對齊到下一個 4-byte 邊界。映射起點與 buffer 綁定起點可能不同。buffer 相對位置為 mapOffset 加上記錄位移，再減去 bindOffset。

若長度為全 1，`full_stream.py` 從同一執行緒編號的 `N.data.pvrcbn.part` 取資料。這裡的全 1 代表外部資料，與 `vkMapMemory` 的 `VK_WHOLE_SIZE` 用途不同。data part 的 28-byte 檔頭在 +20 有 u64 執行緒 ID，隨後重複 u32 UID、u32 byteCount、原始 bytes。下一筆 UID 對齊到 4 bytes，最後一筆資料不補齊。讀取器核對執行緒、UID 唯一性及長度，將所有外部資料按 UID 排序。原生播放器每遇到一筆外部更新就依序取一筆，檢查映射範圍，結尾須剛好用完。這依賴樣本中兩種記錄的順序一致。

`full` 錄製層在映射時建立快照，在提交前、flush、解除映射及釋放時，按 4 KiB 分段比較並合併相鄰變化，寫入 `0x04020003`。`MTKCarbon record --profile full` 將超過 256 KiB 的單次更新存入同一 ZIP 的資料成員，其餘直接內嵌。只在首度取樣即解除映射時，允許把變動範圍中間未改動的全零頁一起寫入。若曾提交、flush、invalidate 或在釋放時取樣，就保留分段。只設 `MTK_FULL_LOG` 的原始事件收集流程仍全部內嵌。invalidate 後更新快照。這種方式記下取樣點之間的差異，無法逐次追蹤 CPU 寫入，也無法僅靠差異判定寫入者。

早期 SNL 單幀原始碼輔助實驗中，一份樣本共有 79 筆更新，其中 66 筆為外部資料。編號 31 的提交（從 0 編號）前的 uniform buffer 需要 256-byte 對齊，lavapipe 原生為 16 bytes。錯誤使用 16 時，原廠播放器仍回報成功但畫面不符。

## 執行緒、裝置位址與生命週期

`dynamicrenderingsecondary` 等錄檔有多個 calls part。工作執行緒的最外層標籤 2 含執行緒資訊，版本取自主執行緒。觀察到部分連續區段以兩個 u32 起始，分別為 1 與下一筆呼叫的全域 UID。`full_stream.py` 的 `_runs` 用這些標記、對齊與後續 opcode 特徵分段，再按 UID 合併。這一步有誤判風險，遇到重複或順序矛盾的 UID 會拒絕。MTKCarbon 的 `full` 錄製層將事件序列化到單一 calls part，沒有重建原始主機執行緒排程。

| 錄檔中的數值 | 回放時如何處理 |
|---|---|
| Vulkan 物件 handle | 建立物件後把原代號對應到本次的 handle。數值 0 表示空物件。 |
| `vkMapMemory` 輸出指標 | 查找本次映射的起點和長度。解除映射或釋放記憶體時移除關聯。 |
| `VkDeviceAddress` | 重新查詢 buffer 或加速結構的位址，保留原址在資源內的位移。 |

例如原底址為 `A`、本次底址為 `B`、資源大小為 `S`，則 `A + d` 轉成 `B + d`，條件為 `0 ≤ d < S`。明確的位址欄位可保留空值，非空且查無範圍時停止。Helios 會銷毀上傳緩衝區，再將較小的物件配置到舊範圍的一部分。因此播放器在 `vkDestroyBuffer`、`vkDestroyAccelerationStructureKHR` 時撤除原位址範圍。不同底址的有效區間若重疊，會視為無法判定。

光追的每個 shader binding table 參數包含一個 u64 指標標記，以及 `deviceAddress`、`stride`、`size` 三個 u64。結構內的裝置位址可逐欄轉換。若位址藏在映射更新、vkCmdUpdateBuffer 或 push constants 的原始資料裡，[addresses.hpp](../native/addresses.hpp) 從資料開頭每 8 bytes 檢查一次，命中已知範圍才改寫。實例資料 `VkAccelerationStructureInstanceKHR` 的 +56 就是這類參照。這種推斷可能誤改與位址同值的整數，也可能漏掉非對齊位置。驅動提供的 shader group handle 則要求逐位元組相同，不保證跨驅動相容。

早期 `sascha` 輔助模式由即時應用程式提供間接繪圖緩衝區及 shader binding table，`sascha_data.py` 僅索引並覆寫部分繪圖參數。獨立模式的位址轉換和資源重建由原生播放器負責。

## 如何從呼叫序列界定一幀

ZIP 成員、calls 區塊、UID 和輸出的影像序號各有不同用途。呈現式測試以 `vkQueuePresentKHR` 計數，例如 [vkmark 連續 60 幀](../reports/vkmark60.json)。離屏播放要求零次呈現，必須另外選取讀回時機。目前 `full.py` 錄製多幀且選用 57,600 bytes 的即時讀回緩衝區時，在 metadata 的標籤路徑 `3 → 1 → 8` 寫入 u32 值 64，讓原廠工具在每次 `vkQueueWaitIdle` 後推進幀號。啟動期間的等待也會被計入。

下表列出各測試的讀回規則。等待從 0 編號，略過 `--skip-waits` 次，再每隔 `--wait-stride` 次讀回一次。錄檔本身沒有一個適用所有程式的固定間隔。

| 60 幀測試 | 讀回的等待編號 | 每幀內容 |
|---|---|---|
| InVitro2 | 2 至 61 | 57,600 bytes RGBA8。重複提交同一個已錄好的命令緩衝區 |
| Helios V4 | 17、19、…、135 | 直接光與間接光兩層 RGBA32F，合計 460,800 bytes |
| Helios V6 | 18、20、…、136 | 同樣兩層。第一幀前另有一次頂層加速結構更新 |
| [SNL Aster Basin 測試程式](../tests/snl60.py) | 0 至 59 | 每幀另建一個 57,600 bytes 的暫存緩衝區 |

[dEQP 原版 blend 批次](../reports/deqp-batch1000.json) 另有不同的邊界。每個測項在傳輸完成後呼叫 `vkInvalidateMappedMemoryRanges`，觀測層在成功後讀回 32 × 32、共 4,096 bytes。按 QPA 順序比對 1,000 筆結果，涵蓋四種原始像素格式，其中有重複影像。這與[改寫 SimpleDraw 連續繪圖](../reports/deqp1000-adapted.json) 的 1,000 幀 RGBA8 是兩個實驗。讀回規則可查 [check.cpp](../tests/aster_readback/check.cpp)。`--frames` 指定預期輸出數量，播放器仍會執行到錄檔結束。

## 支援邊界

* `full` 表示直接依錄檔重播已實作的呼叫。錄製器收錄已驗證的裝置、表面、影像及記憶體查詢和部分 DebugUtils 名稱與標籤。陣列輸出先核對回傳數量與容量，不記錄不完整的查詢結果。記憶體類型、heap 等固定長度陣列的未使用欄位補零。播放器按已知大小跳過部分查詢，僅接受已實作的 `pNext` 與命令形狀。自訂 allocator、光追加速結構以 `ppGeometries` 傳入的指標陣列及非空的 `pShaderGroupCaptureReplayHandle` 均不支援。未攔截的呼叫可能沒有進入錄檔。成功產檔或載入不能代替輸出比對。
* 目前的錄檔從建立 instance 和裝置開始，循序執行到銷毀。沒有從任意中間幀還原全部資源狀態的機制，也沒有驗證通用多裝置、跨佇列同步或任意硬體的記憶體配置。原生播放會提交錄檔內的著色器和命令，限用可信來源。
* 目前 `full` 寫入器限制事件總量為 3.5 GiB，超過 512 MiB 時分為最多 2 MiB 的區塊。讀取器最多接受 64 個 calls part，原生播放迴圈最多處理 500,000 筆記錄。支援單一佇列族、尺寸固定且可傳輸的單層 RGBA8 / BGRA8 交換鏈，含 UNORM 和 sRGB。寬高各為 1–4096，交換鏈影像數為 1–32，須與回放驅動建立的數量相符。這些是實作限制，其他專用模式另有上限。
* `vkGetShaderBinaryDataEXT` 的回傳資料和 `vkCreateShadersEXT` 的輸入可能使用外部二進位資料。當長度欄為 `UINT64_MAX` 時，播放器會依序取出外部區塊，先核對完整長度再使用。Mesa 的原生 shader binary 必須搭配相容的裝置和驅動。

## renderheadless 離屏流程

專用模式保留原有的固定工作負載與 shader 驗證，同時由 `full` 層錄下實際提交的呼叫，包括上傳、三次索引繪製與線性影像讀回。新版 MTK 錄檔經 `mtk-full --offscreen` 播放，由觀測層讀出 1024×1024 RGBA8。原廠與舊版精簡錄檔仍使用專用解碼器。回歸另核對零索引繪製、非全不透明背景及自動選擇播放模式。

## 獨立 triangle 實驗

原廠 Sascha GLSL triangle 的單幀錄檔包含兩次 staging copy。用 map、bind 與 copy 的關係還原 72 bytes 頂點資料與 12 bytes 索引資料。沿 descriptor、映射和實際提交找出 192 bytes uniform。取出兩段 SPIR-V，核對指定 shader 的雜湊，再由本機 Vulkan 重建一張 RGBA8 圖。解碼器對固定的呼叫形狀與查詢長度有要求。不能套用到任意 Vulkan triangle。

自製檔案將上述三個 buffer 的輸入改用 vkCmdUpdateBuffer，移除單三角形不需要的深度附件。寫入一組簡化的 headless swapchain、render pass、framebuffer、descriptor 及圖形管線。在 `examples/triangle.pvrcbn` 和 `examples/no_draw.pvrcbn` 中，vkCmdDrawIndexed 的 +12 由 3 變為 0。解壓後其他位元組完全一致，可用以下方式驗證。

```bash
python3 - <<'PY'
import bundle, reader
a, b = [next(bundle.read_parts('examples/' + n + '.pvrcbn'))[1]
        for n in ('triangle', 'no_draw')]
hit, = [r for r in reader.index(a)['candidates'] if r['name'] == 'vkCmdDrawIndexed']
assert [(i, x, y) for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y] == [
    (hit['offset'] + 12, 3, 0)]
print(hit)
PY
```

## EGL 與 OpenGL ES

同一代 `.pvrcbn` 可以容納 EGL / GLES。以下結論來自 Linux x86-64、單一 calls 執行緒的 dEQP pbuffer 錄檔。EGL 呼叫屬於 `0x01xxxxxx`，GLES 屬於 `0x02xxxxxx`。Vulkan 使用的 `0x04xxxxxx` 參數規則不能直接套用。MTKCarbon 產生的 `PVRT.SLE` 描述中，寬度表的欄位 1 與 2 分別對應 EGL 和 ES。詳見 [GLES 編碼](../gles_record.py)、[攔截層](../native/gles_layer.cpp) 和 [GLES 解碼](../gles_play.py)。

- 擷取以 `eglGetDisplay`、`eglInitialize`、`eglBindAPI`、`eglChooseConfig`、`eglCreatePbufferSurface`、`eglCreateContext` 和 `eglMakeCurrent` 建立可回放的單一 EGL 環境。`0x01020004` 記錄設定屬性配對。GLES 名稱和 uniform location 需要在本次 context 重新建立對應。錄檔的指標代號不能直接解參照。
- `0x0200005c` 是本次驗證的 `glReadPixels`。一般全幅圖形讀回使用 x、y、寬、高、格式及型別。`GL_RGBA/GL_UNSIGNED_BYTE` 以左下角為原點，160×90 共 57,600 bytes。播放器重新執行 shader、清除、繪製及讀回。輸出資料與圖庫分開儲存，不從參考圖片重建幀。
- `0x0200005f` 對應 `glSampleCoverage`。錄製時依序寫入 32 位元浮點數 value 和擴充為 32 位元無號整數的 invert，保留每次繪製使用的取樣覆蓋率與反相設定。
- `0x020000b8` 對應 `glGetInteger64v`。依序讀取 32 位元 pname、64 位元輸出指標記號、64 位元錯誤數、帶長度的 GLint64 陣列。GL 狀態的分量數由 API 規定，例如 `GL_PRIMITIVE_RESTART_FIXED_INDEX` 是一個值，`GL_COLOR_WRITEMASK` 是四個值。格式清單的長度由本機對應的數量查詢取得。確認長度後才呼叫驅動，綁定名稱經物件表轉換後核對。
- 本次狀態查詢樣本的 `glGetBufferParameteriv` 和 `glGetBufferParameteri64v` 分別是 `0x0200003b` 及 `0x020000b4`。target 和 pname 各佔 32 位元，後接指標記號、錯誤數及帶長度的單值陣列。查詢映射狀態時必須保持實際的映射，直到錄檔中的取消映射指令。實測範圍限同一目標的連續查詢，未涵蓋任意交錯呼叫或部分寫入的顯式 flush。
- `0x020000a7` 對應 `glDrawRangeElements`。前五個 32 位元欄位依序為 mode、start、end、count、type，接著是 64 位元 indices。非零的 indices 後有長度及索引資料。使用元素緩衝區時 indices 是位移，資料長度為零。開啟 `GL_PRIMITIVE_RESTART_FIXED_INDEX` 時，依索引寬度辨識 `0xff`、`0xffff` 或 `0xffffffff`，這些重啟標記不參與頂點範圍檢查。
- 在連續重啟標記之間，原廠可能錄下 count 為零且仍附帶頂點屬性的繪製。實測範圍 0 至 209 的 `vec2` 浮點屬性帶有 1,680 bytes。一般索引與實例化繪製的空呼叫也曾出現位移 `0xfffffffffffffff8` 及 16 bytes 的屬性資料。播放器驗證並讀完這些欄位，維持下一個指令的位置，不用這個位移配置記憶體。相關測試見 [GLES 索引範圍驗證](../tests/test_gles_range.py)。
- GLES3 transform feedback 的物件建立、綁定與刪除依序為 `0x020000af`、`0x02000093`、`0x020000a2`，暫停與恢復為 `0x020000d0`、`0x020000d5`。物件名稱由播放器映射，查詢物件另有獨立的名稱表。`glGetQueryObjectuiv` 使用 `0x020000bc`。可用性旗標隨執行時序改變，最終寫入的圖元數須與錄檔一致。
- `0x020000c2` 對應 `glGetTransformFeedbackVarying`。本次成功查詢的樣本依序存放 32 位元的 program、index 和 bufSize，再放四個 64 位元的輸出指標記號及 64 位元錯誤數。輸出依參數順序以帶長度的陣列儲存，空的 length 指標省略對應陣列。驗證名稱至第一個 NUL、型別及大小，讀完 bufSize 和對齊填充後再解析下一個指令。
- GLES3 的 `0x020000bb` 對應 `glGetProgramBinary`。本次樣本有 program、容量、三個輸出指標記號及錯誤數，再依序保存實際長度、格式和帶長度的二進位資料。已驗證的 Mesa 格式為 `0x875f`，容量等於實際長度。程式連結後先核對頂點屬性位置，只有不符時才重新綁定並連結，避免多餘的綁定改變二進位內容。
- `0x020000d1` 對應 `glProgramBinary`，含程式、格式、指標記號、帶長度的資料、長度、錯誤數和連結表。僅重載同一程式剛在本機匯出且與錄檔逐位元相同的資料。重載後清除該程式的 uniform 位置對照。`0x0200004b` 和 `0x0200004c` 分別是浮點和整數 uniform 查詢，結果依實際寫入的分量數與原始位元比對。
- 原版離屏 dEQP 常無交換動作。錄製器把可辨識的全幅读回界定成幀並插入 `eglSwapBuffers`，以便原廠端控制播放。播放端的 EGL 觀測層可指定 `MTK_GLES_RGBA8=1` 與 `MTK_GLES_D24S8=1`，避免對應至其他顏色、深度或模板位數。
- 計算工作包括 `glDispatchCompute`、間接派送與同步。依序保存 SSBO、原子計數器或 RGBA32UI 的實際讀回。指令內 blob 的長度欄可為 64 位全 1，代表依順序讀取外部資料。這只在已測試的呼叫布局有驗證。`--frames` 在計算測試代表讀回次數，一個 dEQP case 可有零或多次讀回。
- 還未驗證任意 context 切換、完整 GLES 擴充集、任意頂點格式、所有 framebuffer 或混合圖形與運算的錄製流程。未取得輸出的查詢、效能和編譯測試不會被判定為畫面一致。

## Vulkan 多裝置與特殊資料

同一實體 GPU 的多個邏輯裝置以及額外 instance 已由 `device_group`、`multiview` 等抽測確認。錄製層按 loader dispatch table 選擇所屬裝置，分離映射和上傳狀態。播放端追蹤每個 queue、command buffer 所屬的裝置。裝置位址表仍假定已辨識的錄製位址區間沒有互斥的別名。原廠端無法直接重定位的原始指標資料另見[加速結構](../tests/as_relocate/README.md)和[緩衝區](../reports/binding-model.md)的限制。

`VkWriteDescriptorSet` 的未使用欄位即使指標非空，也可能序列化零個元素。`lineStipplePattern` 是 16 位參數，在實測封包佔 4 bytes。

部分原廠檔省略了 `VkIndirectCommandsTokenDataEXT` 的 union。讀取器核對 offset 及下一個 token 的結構標記後，才依管線資訊重建。[計算案例](../reports/dgc.json)要求唯一的單字 push constant 範圍。[稀疏頂點案例](../reports/vk-dgc-sparse-vertex.json.gz)要求同一 layout 的現有圖形管線都只用同一個靜態頂點綁定點。找不到綁定點、有歧義或使用動態頂點輸入時，讀取器拒絕推測。

原廠播放器無法重定位間接命令資料內的稀疏頂點位址。對這種單一、由主機寫入的 32-byte 序列，MTK 錄製器用 `vkCmdBindVertexBuffers2` 記錄實際緩衝區、大小與步幅，保留 `vkCmdExecuteGeneratedCommandsEXT`、原本位於偏移 16 的 DRAW 及序列步幅 32。位址必須唯一對應到已查詢的稀疏緩衝區起點，錄製器在提交前再核對映射內容。若頂點綁定已變動，錄製會失敗。這項轉換保留繪製結果，兩份錄檔的 token 編排不同。

## 驗證依據

* [原廠錄製選項](https://docs.imgtec.com/tools-manuals/pvrcarbon-manual/html/topics/pvrcarbon-recorder/appendices.html)與 [CLI](https://docs.imgtec.com/tools-manuals/pvrcarbon-manual/html/topics/additional-pvrcarbon-clis.html)。
* [dEQP 填充測試](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/api/vktApiFillBufferTests.cpp)。
* [Sascha Vulkan](https://github.com/SaschaWillems/Vulkan/tree/4415c09b08f3042d12c018944cc6641e1cca07d3/examples) 與 [vkmark](https://github.com/vkmark/vkmark/tree/83a128d65b1adddfacb4fa2e555a7e90817a7266/src/scenes)。
* 專用模式見 writer.py、reader.py、compute.py、clear.py、snl_data.py、sascha_data.py。獨立模式見 full.py、full_stream.py、native/pack.hpp、native/unpack.hpp 及 native/stream.hpp。原廠工具只用於產生對照樣本、匯出和交叉驗證。
