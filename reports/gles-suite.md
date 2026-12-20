# dEQP GLES 離屏測試

Linux x86-64、Mesa llvmpipe、EGL surfaceless 與 PVRCarbon 2026 R2。使用原版 dEQP `5a753600d05655bbd0284675ef50f7ed062106a7`。完整測項、QPA 狀態及逐張 SHA-256 見 [gles-suite.json](gles-suite.json)。

| 測項 | 原生通過 | 每方向讀回影像 |
|---|---:|---:|
| GLES2 `functional.color_clear.*` | 19/19 | 278 |
| GLES3 `functional.color_clear.*` | 19/19 | 278 |
| GLES31 `functional.primitive_bounding_box.clear.*clear` | 3/3 | 6 |

每方向共 562 張 160×90 RGBA8，保留 alpha，從最下列開始比對。以程式呼叫 `glReadPixels` 的時點取樣，原版 dEQP 的離屏測試不呼叫 `eglSwapBuffers`。原生、MTKCarbon 錄製時、MTKCarbon 播放原廠錄檔，以及 PVRCarbonPlayer 播放 MTKCarbon 錄檔四組資料逐位元組一致。兩組錄製皆檢查測項通過狀態。

原廠播放器預設可能選到 RGB10_A2，測試透過 `MTK_GLES_RGBA8=1` 選擇與原程式相同的 RGBA8 配置。GLES2、GLES3 及計算測試停用了部分 Mesa 選用擴充，避免重設狀態時呼叫原廠播放器無法執行的指令。GLES31 邊界框測項保留原始擴充；原廠播放自己的錄檔會在 `glPrimitiveBoundingBoxEXT` 回報未實作。雙向交叉測試核對的是清除顏色，MTKCarbon 錄製時將清除操作轉成等效的離屏序列，沒有驗證邊界框對三角形的影響。

另跑 GLES31 `functional.compute.basic.*` 41 個測項，使用 `MESA_GLES_VERSION_OVERRIDE=3.1`。本報告檢查原生和原廠錄製的測項結果、計算指令及原廠播放能否完成。這 41 項另有 [SSBO 雙向交叉驗證](gles-ssbo.md)，共比對 48 次緩衝區讀回結果，未列入上述影像數量。

## 重現

需使用 Python 3、C++17、Mesa EGL、libpng、EGL 及 GLES 開發標頭。Debian 套件包含 `libegl-dev libgles-dev libegl-mesa0 libgl1-mesa-dri libgles2 libpng16-16t64`。將 `PVR` 設為原廠工具安裝根目錄。從專案根目錄執行，套件及結果目錄需使用新路徑。

```sh
make gles
python3 tests/get_gles_suite.py /tmp/mesa-gles
python3 tests/gles_suite.py "$PVR" /tmp/mesa-gles \
  /usr/lib/x86_64-linux-gnu/libEGL.so.1 /usr/lib/x86_64-linux-gnu/libGLESv2.so.2 \
  /tmp/gles-run
```

下載工具從 [Mesa 公開映像庫](https://registry.freedesktop.org/v2/mesa/mesa/debian/x86_64_test-gl/tags/list) 取得已固定 SHA-256 的測試層，核對後只解出 GLES2、GLES3 和 GLES31 的程式及資源。可用 `--layer /path/to/mesa-layer.tar.gz` 讀取本機相同的壓縮檔。
