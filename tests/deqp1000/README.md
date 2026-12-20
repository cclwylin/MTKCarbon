# dEQP SimpleDraw 單次執行 1,000 幀

此測試改編自 VK-GL-CTS 的 [SimpleDraw](https://github.com/KhronosGroup/VK-GL-CTS/blob/c9056165c920332b4a208142a567b50b7fe3ed51/external/vulkancts/modules/vulkan/draw/vktDrawSimpleTest.cpp)。正式的 dEQP 測項名稱為 `dEQP-VK.draw.renderpass.simple_draw.simple_draw_triangle_list`。這份改編版用於錄製、回放及比對影像，不能用於宣告 CTS 合規。

`build.py` 會驗證上游 C++ 原始碼及兩個 VertexFetch 著色器的 SHA-256，取出建立頂點、綁定管線及繪製三角形的程式碼，並將框架的呼叫換成 Vulkan C API。著色器原始碼保持不變。`batch.cpp` 提供獨立離屏迴圈，首幀使用原本的藍色，之後用頂點顏色的紅、綠通道編入幀號，每幀執行一次 `vkCmdDraw(6, 1, 2, 0)`。每份錄檔只用一個 Vulkan instance 和一個 device。

## 重現

使用 Linux x86-64、Mesa lavapipe、C++17、Python 3、Vulkan SDK、glslangValidator 與 PVRCarbon 2026 R2。先把 `VK_DRIVER_FILES` 指向 lavapipe 的 ICD JSON。從專案根目錄執行，最後一個路徑需為新目錄。

```sh
make native/mtk-full native/libfull.so tests/aster_readback/libcheck.so
python3 tests/deqp1000/build.py /tmp/simpledraw
python3 tests/deqp1000/run.py /opt/PVRCarbon /tmp/simpledraw/deqp1000 /tmp/simpledraw-run
```

建置時可指定 `--cts /path/to/VK-GL-CTS` 使用本機的 `c9056165c920332b4a208142a567b50b7fe3ed51` 版本。預設會從 GitHub 下載這三個檔案並保留在建置目錄。

## 比對方式

每幀把 160×90 RGBA8 影像複製至同一個 57,600 位元組的暫存緩衝區。以 `vkQueueWaitIdle` 為幀界線，保留 alpha。兩個錄製器各啟動一次程式，各輸出一份錄檔，再由另一個播放器各播放一次。另執行一次不載入任何錄製器的程式直接讀回原始影像。錄製時的讀回層放在錄製器下方，測試程式本身只寫入頂點資料。

`run.py` 透過 PVRCarbonToTxt 確認兩份錄檔各有 1,000 組繪圖、複製、提交及等待指令，繪圖幀號從 0 到 999。每個輸出串流都必須有 57,600,000 位元組和 1,000 個不同的影像雜湊值。測試分別比對每一幀的原始位元組及 SHA-256，另檢查兩個錄製結果和兩個回放結果是否都與直接讀回一致。

執行目錄保留錄檔、五份原始影像串流、指令清單、日誌與 `deqp1000-adapted.json`。[本次報告](../../reports/deqp1000-adapted.json) 收錄所有 5,000 個逐幀雜湊值。
