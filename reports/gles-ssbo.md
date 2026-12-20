# dEQP GLES 3.1 計算著色器雙向驗證

原版 dEQP 清單中 `dEQP-GLES31.functional.compute.*` 的 **195 項測試**，在 Mesa 原生執行、PVRCarbon 錄製和 MTKCarbon 錄製時，QPA 結果均為 Pass。以下每組各錄一次，兩個方向各與該組的原生讀回逐位元組比較。兩套工具各自播放自己的錄檔，以及 MTKCarbon 錄製時的即時讀回也得到相同結果。

| 測試組 | 測項 | 讀回次數 | 每次執行總位元組 | PVR → MTK 相異位元 | MTK → PVR 相異位元 |
|---|---:|---:|---:|---:|---:|
| `basic.*` | 41 | 48 | 5,518,320 | 0 | 0 |
| `shared_var.*` | 136 | 136 | 177,776 | 0 | 0 |
| `indirect_dispatch.*` | 18 | 18 | 608 | 0 | 0 |
| 合計 | 195 | 202 | 5,696,704 | 0 | 0 |

每個方向共讀取 194 次著色器儲存緩衝區（SSBO）、4 次原子計數器及 4 張 RGBA32UI 整數影像。基本組包含沒有讀回的空著色器測項，也有測項會讀回多次，因此用 `--frames 48` 指定整組的讀回總次數。觀測程式 [ssbo.c](../tests/ssbo.c) 在 CPU 讀取映射緩衝區及呼叫 `glReadPixels` 時依序擷取資料。整數影像從最下列開始，每個通道保留 32 位元，包含 alpha。[逐筆報告](gles-ssbo.json) 列出所有測項、輸出順序與 SHA-256。

間接派送測試會讀取包含填補空間的完整結果陣列。PVRCarbon 預設將儲存緩衝區的間距對齊至 256 位元組，使該組讀回共 9,728 位元組。測試僅在此組的原廠錄製階段設定 `PVRCARBON_align_storage_buffer=16`，與 llvmpipe 實際的 `GL_SHADER_STORAGE_BUFFER_OFFSET_ALIGNMENT` 一致。此時兩邊都讀取 608 位元組，直接比較原始內容，沒有裁切或重排。

另取上述測項中的 `copy_ssbo_single_invocation` 作單獨對照。改動原廠錄檔內預存讀回值的 1 位元，MTKCarbon 播放結果維持不變。改動輸入緩衝區的 1 位元，輸出也只在對應位置改變 1 位元，符合該著色器逐位反相的運算。

## 重現

使用 Linux x86-64、Mesa llvmpipe、EGL surfaceless、PVRCarbon 2026 R2 及與 [GLES 離屏測試](gles-suite.md) 相同的 dEQP 版本與開發套件。另需 C 編譯器。程式會設定 `MESA_GLES_VERSION_OVERRIDE=3.1`，並停用部分原廠播放器無法在重設狀態時處理的 Mesa 選用擴充，完整清單見 JSON。將 `PVR` 設為原廠工具安裝根目錄。已有相同版本的測試套件時可直接沿用，新結果目錄需尚未存在。

```sh
make gles
python3 tests/get_gles_suite.py /tmp/mesa-gles
python3 tests/gles_ssbo.py --extended "$PVR" /tmp/mesa-gles \
  /usr/lib/x86_64-linux-gnu/libEGL.so.1 /usr/lib/x86_64-linux-gnu/libGLESv2.so.2 \
  /tmp/compute-proof
./MTKCarbon play /tmp/compute-proof/suite/pvr.pvrcbn --profile gles --frames 48 -o checked.bin
cmp checked.bin /tmp/compute-proof/suite/native.bin
```

省略 `--extended` 時，只執行 `basic.*` 與單一測例對照。完整執行另產生 `shared_var/` 與 `indirect_dispatch/` 目錄。播放這兩組時，分別指定 `--frames 136` 和 `--frames 18`。
