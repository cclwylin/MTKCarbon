# 驗證 renderheadless 的 RGBA 輸出

此測試層用於 Linux x86-64、Mesa lavapipe 的單裝置 `renderheadless` 測項。原始範例寫出的 `headless.ppm` 只有 RGB。測試層在 GPU 工作完成後，從程式以 `vkMapMemory` 映射的傳輸目的地逐列取出 RGBA8，保留 alpha。原始場景與新版 MTKCarbon 錄檔的線性影像依據 `vkGetImageSubresourceLayout` 的 offset 及 rowPitch 讀取。早期 MTKCarbon 錄檔採用緊密排列的 buffer。兩者都輸出 1024 × 1024 × 4 位元組。

新版錄製流程依序使用 `VK_LAYER_MTK_render` 驗證範例與處理零繪圖測試，再由 `VK_LAYER_MTK_full` 記錄實際指令。新版 MTK 錄檔在 `mtk-full --offscreen` 播放時，由同一觀測層取得像素。原廠與舊版 MTK 錄檔仍由 `mtk-renderheadless` 重播。

在專案根目錄執行以下命令。請指定含有 `renderheadless` 執行檔的目錄，讓 `VK_DRIVER_FILES` 指向已安裝的 lavapipe ICD，並將 `PVR` 設為 PVRCarbon 2026 R2 的安裝目錄。結果目錄須為新目錄。

```sh
make
python3 tests/regression_render.py /path/to/bin render-check --pvr "$PVR"
```

腳本會在結果目錄內保存 `renderheadless.json`、各次執行的日誌及 RGBA 檔。加上 `--reference /path/to/reference.pvrcbn` 可沿用對應版本的原廠錄檔。這時會略過原廠錄製當下的回讀，兩套播放器都會以原始程式獨立執行的輸出為基準。

* 基準測試取自原始程式獨立執行時的 GPU 輸出 `native.rgba`。錄製時，將測試層置於錄製器下方、最接近驅動程式的位置，分別回讀 `pvr_live.rgba` 及 `mtk_live.rgba`，並與基準逐位元組比對。兩套播放器再分別讀入兩份錄檔，與對應的錄製當下回讀結果比對。
* 零繪圖測試只在 MTKCarbon 錄製時把三次繪圖的 indexCount 改成 0。錄製時的 `mtk_live_no_draw.rgba` 與兩套播放器都應只輸出背景色。
* Alpha 測試在原廠錄檔的副本中，把清除色的 alpha 從 1.0 改為 0.25。原廠播放器須維持相同 RGB，且背景與三角形像素的 alpha 應分別為 64 與 255。再以完整 RGBA 比對 MTKCarbon 的回放結果。

測試層只針對這兩種已知回讀路徑。執行中的目標程式須等候 GPU 作業完成後，才映射可直接由主機讀取的 coherent memory。
