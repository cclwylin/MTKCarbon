# 轉換與裁切錄檔

`convert` 轉換整份錄檔。`trim` 只輸出選取的畫面，也可只留下某一幀中的一段 draw。兩者都建立一個新的 `.pvrcbn`，可直接交給 MTKCarbon 或 PVRCarbonPlayer。已存在的檔案不會被覆寫。請只使用可信任的錄檔，轉換過程會執行實際 GPU 命令。

| 輸入 | 整份轉換 | 選取幀 | 單幀選取 draw | 相依工具 |
|---|---|---|---|---|
| RenderDoc `.rdc`，Vulkan | 可 | 固定為 0 | 可 | RenderDoc，選 draw 另需 GFXReconstruct |
| GFXReconstruct `.gfxr`，Vulkan | 可 | 可 | 可 | GFXReconstruct |
| PVRCarbon 或 MTKCarbon `.pvrcbn`，Vulkan | 已是目標格式 | 可 | 可 | GFXReconstruct |
| `.pvrcbn`，EGL / GLES | 已是目標格式 | 可 | 可 | 支援的 EGL pbuffer 與 GLES 驅動 |

## 用法

在專案根目錄執行。範例 `all_frame2.rdc` 記錄動畫的第三幀。它在錄檔內的索引是 0。`--draws 1-2` 保留第二與第三次繪製，對應此例的 RenderDoc 事件 10 和 12。RenderDoc 事件 ID、場景時間與幀內 draw 索引是不同欄位。

```bash
./MTKCarbon convert all_frame2.rdc -o complete.pvrcbn
./MTKCarbon trim all_frame2.rdc --frame 0 --draws 1-2 -o middle.pvrcbn
./MTKCarbon convert scene.gfxr -o converted.pvrcbn
./MTKCarbon trim scene.gfxr --frames 1-3 -o three.pvrcbn
./MTKCarbon trim original.pvrcbn --frame 3 --draws 1-2 -o two-draws.pvrcbn

./MTKCarbon play middle.pvrcbn --profile full -o middle.rgba
./MTKCarbon play three.pvrcbn --profile full --frames 3 -o three.rgba
sha256sum middle.rgba
```

還原上述六幀範例時，`middle.rgba` 是 160 × 90 RGBA8，包含 alpha，SHA-256 為 `6026d0cf10012693b1ffca8ad7db50d9ca393a3e19b08a4008372886bf2bb9fb`。GLES 請改用 `--profile gles`。若要播放 12–16 共五幀，輸入 `--frames 12-16` 裁切，再以 `--frames 5` 播放輸出。

- 幀與 draw 都從 0 起算且包含兩端。`--frame`、`--frames` 可接單值或範圍。`--draw`、`--draws` 的範圍必須在同一幀。N 到 N+M 共保留 M+1 次 draw。
- Vulkan 按佇列提交及次級命令緩衝區實際執行順序編號。每個 indirect、multi-draw 或 mesh task 的繪製 API 呼叫算一次。clear、dispatch、傳輸和同步保留。裁切 draw 會改變畫面，也會改變後續命令所讀取的繪製結果。
- 輸出 JSON 的 `source_frame_sha256` 對應完整幀，`frame_sha256` 對應裁切後的回放。整幀裁切要求原幀與輸出相同。選取部分 draw 時以篩選後的命令流重播作對照，測試另以原生程式直接繪製同一段 draw 作獨立對照。
- 可讀取幀索引 0–999。`--timeout` 預設每個外部播放程序 1,800 秒。中間檔位於輸出目錄的暫存子目錄，可能比壓縮輸入大很多。只有成功驗證才會發布最終錄檔。

## 工具安裝

先完成[主程式建置](../README.md)。此實作用 Linux x86-64、Mesa lavapipe 25.0.7、支援 `VK_EXT_headless_surface` 的 Vulkan ICD 和單一軟體執行緒測試。`VK_DRIVER_FILES` 應指向本機 ICD。相依工具可安裝在系統或指定目錄。以下示範使用 Debian 12 的 amd64 套件，另需 liblz4、X11 及 XCB 等執行庫。

```bash
tools=$(mktemp -d)
export LP_NUM_THREADS=1 OMP_NUM_THREADS=1
bash tests/rdc/acquire.sh "$tools/renderdoc"
source "$tools/renderdoc/env.sh"
export RDC_PYTHON=python3.11

curl -fL 'https://deb.debian.org/debian/pool/main/g/gfxreconstruct/gfxreconstruct_0.9.18+dfsg-1_amd64.deb' \
  -o "$tools/gfx.deb"
echo "d17b126edef4d7a506e1d7a511aee455f477e78c1703b78ac1730fa19baf0218  $tools/gfx.deb" | sha256sum -c -
dpkg-deb -x "$tools/gfx.deb" "$tools/gfx"
export GFXROOT="$tools/gfx/usr"
```

`--rdc-python` 可指定能匯入 `renderdoc` 模組的 Python。`--gfx-root` 可直接指定 GFXReconstruct 安裝前綴。建立錄檔無須原廠工具。以下驗證另需將 `PVR` 指向原廠安裝目錄。

## 驗證與限制

- RenderDoc 的[重現步驟](../tests/rdc/README.md)涵蓋六份單幀錄檔。核對 30 次事件讀回、全幀與中間兩次 draw 的[12 份輸出](../reports/rdc.json)，另測 [Sascha triangle 和 texture](../reports/rdc-sascha.json)。兩套播放器合計 28 次與原生 RGBA8 一致。
- [Vulkan 命令列測試](../reports/trim.json)以同一場景的 GFXReconstruct、原廠與 MTK 錄檔驗證 7 種操作，每套播放器比對 18 幀。另對 LZ4 與未壓縮的中間格式各測 6 幀 × 10 種連續 [draw 範圍](../reports/trim-draw.json)。[實際場景](../reports/trim-benchmarks.json)包括 vkmark cube 的 60 幀整份轉換及 Aztec 的單幀裁切。
- RenderDoc 1.24 單幀 Vulkan 重播使用 `OpenCapture` 已完成的幀。`native/rdc_shim.cpp` 將實際呈現影像在 GPU 內複製至可讀交換鏈，錄下重播和複製命令。CPU 讀回僅供核對。只接受末尾一次 present、單層單採樣的 RGBA8 或 BGRA8。未涵蓋 D3D、OpenGL、無呈現的擷取及所有 RenderDoc 版本。
- Vulkan 裁切在起始幀恢復 GFXReconstruct 狀態，先驗證完整幀再篩選 draw。暫存 `.gfxr` 僅供內部使用。多佇列繪製順序不明、跨選取邊界重用同一段命令、裝置產生命令、無法解碼的 pNext 或超出範圍時會拒絕。可處理的 Vulkan 呼叫受 [full 播放器](FORMAT.md)限制。
- GLES 使用單執行緒、單 context、單 pbuffer、內嵌資料與 `eglSwapBuffers`。保留較早的 GL 工作來還原狀態，去掉該段的呈現與主機讀回。檔案不一定縮小。尚未支援外部陣列、pixel pack buffer 或純運算讀回裁切。

```bash
python3 tests/verify_trim.py "$tools/trim"
python3 tests/verify_draw.py --gfx-root "$GFXROOT" -o "$tools/draw.json"
bash tests/trim_gles.c
```
