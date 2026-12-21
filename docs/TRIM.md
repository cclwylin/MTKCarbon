# 轉換與裁切錄檔

`convert` 轉換整份錄檔。`trim` 只輸出選取的畫面，也可只留下某一幀中的一段 draw。兩者都建立一個新的 `.pvrcbn`，可直接交給 MTKCarbon 或 PVRCarbonPlayer。已存在的檔案不會被覆寫。請只使用可信任的錄檔，轉換過程會執行實際 GPU 命令。

| 輸入 | 整份轉換 | 選取幀 | 單幀選取 draw | 相依工具 |
|---|---|---|---|---|
| RenderDoc `.rdc`，Vulkan | 可 | 固定為 0 | 可 | RenderDoc，選 draw 另需 GFXReconstruct |
| GFXReconstruct `.gfxr`，Vulkan | 可 | 可 | 可 | GFXReconstruct |
| Aztec Normal 原始 `.pvrcbn`，Vulkan XCB 快照 | 已是目標格式 | 一次一幀 | 尚未支援 | MTKCarbon、Vulkan registry、Mesa lavapipe 26.2.2 |
| 其他已支援的 PVRCarbon 或 MTKCarbon `.pvrcbn`，Vulkan | 已是目標格式 | 可 | 可 | GFXReconstruct |
| `.pvrcbn`，EGL / GLES | 已是目標格式 | 可 | 可 | 支援的 EGL pbuffer 與 GLES 驅動 |

## 直接裁切 Aztec Normal

在 Linux x86-64 使用 Vulkan registry `vk.xml` 和 Mesa 26.2.2 lavapipe。先依[建置說明](../README.md)安裝相依套件，設定 `VK_DRIVER_FILES` 指向該版 lavapipe 的 ICD JSON。若系統沒有安裝 Vulkan registry，請匯出 `VK_XML` 指向 SDK 的 `vk.xml`。裁切時只執行 MTKCarbon，不需要 GFXReconstruct、原廠播放器或中間格式的錄檔。

```bash
make -j2 native/mtk-full tests/rgba/librgba.so
export LP_NUM_THREADS=1 OMP_NUM_THREADS=1
src=Aztec-Normal-1920x1080-1fps-60frames.pvrcbn
./MTKCarbon trim "$src" --frame 30 -o aztec30.pvrcbn
./MTKCarbon play aztec30.pvrcbn --profile full -o aztec30.rgba
```

MTKCarbon 按封包辨識 Carbon 0.17 的單執行緒、單視窗 XCB 快照，解碼 setup 標記、控制代號和外部資料。這條路徑限單一裝置、queue family 0 的單一佇列和三張交換鏈影像。重播使用 headless surface。不同的快照結構、多幀選取或部分 draw 會回報錯誤。

裁切先重播原始工作，在目標幀開始前讀回 storage buffer 和跨幀使用的取樣影像。輸出的 Init 保留資源上傳、描述符更新、布局轉換和同步，移除前幀的 draw、dispatch 及呈現，再透過 Vulkan 傳輸還原資料。MTKCarbon 比對參考重播和輸出的尺寸與全部 RGBA8 位元組，吻合才發布。錄檔保留資源與快照，壓縮後可能比原檔大。

如要用原廠工具獨立核對，設定 `PVR` 指向 PVRCarbon 2026 R2 的安裝目錄，在新的目錄產出 PNG、CSV、重播紀錄與 `comparison.json`。

```bash
python3 tests/verify_snapshot_trim.py --source "$src" --trim aztec30.pvrcbn --out verify30
```

原廠 PVRCarbonPlayer 分別重播原始檔的第 30 幀和輸出檔的第 0 幀，保留 alpha。PVRCarbonToTxt 用來核對來源幀數、輸出的唯一 present、區段邊界、提交及 ROI 呼叫順序。原始視窗錄檔在 offscreen 模式可能出現交換鏈補償警告。實測的兩張 PNG 在 1920 × 1080 下逐位元相同。

## 直接裁切 Manhattan 3.1

在 Linux x86-64 使用 Mesa 26.2.2 llvmpipe、surfaceless EGL 及 Python 的 `zstandard`。GLES 從原始 Carbon 0.17 錄檔直接裁切。可以先用以下步驟產生一份單幀錄檔與同名 JSON。

```bash
export EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe
export LP_NUM_THREADS=1 OMP_NUM_THREADS=1
src=Manhattan-3.1-1920x1080-1fps-60frames.pvrcbn
./MTKCarbon trim "$src" --frame 10 -o manhattan10.pvrcbn
./MTKCarbon play manhattan10.pvrcbn --profile gles --frames 1 -o manhattan10.rgba
```

MTKCarbon 依全域 UID 合併同一 context 跨執行緒的呼叫，重編外部資料 UID，並去除前幀的呈現和主機讀回。選取完整單幀時，可在前一次 swap 後讀回 transform feedback、shader storage 和 atomic counter buffer。裁切檔使用 `glBufferSubData` 將它們還原到原本的 buffer，再恢復 copy-read 綁定。若移除先前的 draw 和 dispatch 後無法重現目標畫面，會保留前幀的運算並重新驗證。完整幀須與原檔 RGBA8 逐位元組相同才會發布。

`regions.init` 含前置狀態和還原指令，`regions.roi` 從目標幀第一筆封包至唯一的 swap，`regions.source_roi` 使用原錄檔 UID。第 0 幀以首次成功綁定 context 後為 ROI 起點。可查看各段的 `recorded_draws`、`recorded_dispatches` 以及有還原時的 `regions.checkpoint_buffers` 和 `regions.checkpoint_bytes`。即使 Init 沒有 draw 和 dispatch，仍可能包含 shader 連結、清除和產生 mipmap 等呼叫。

這份 Manhattan 原檔記錄 RGB10、深度 24。原廠 PVRCarbonPlayer 0.17 在本次 Mesa 環境選用 RGB565。若要交叉比對原廠 RGB PNG，可另用下列環境設定重播原檔和裁切檔。此選項檢查實際色彩格式為 RGB565，沿用錄檔的深度需求。MTKCarbon 的 `glReadPixels` 結果是由下到上的 RGBA8，原廠 PNG 由上到下且沒有 alpha，請按相同列序比較 RGB。一般裁切時不需要設定此選項。

```bash
MTK_GLES_RGB565=1 ./MTKCarbon play manhattan10.pvrcbn --profile gles --frames 1 -o manhattan10-565.rgba
```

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

## 單幀裁切的 Init 與 ROI

用 `trim` 將多幀 Vulkan 或 GLES 錄檔裁成單幀時，會自動在輸出旁寫入同名的 `.json`。例如以下命令輸出 `frame30.pvrcbn` 和 `frame30.json`。請重建上面列出的原生播放器。需要重新錄製的其他 Vulkan 路徑另需 `make native/libfull.so`。兩個輸出路徑都必須是新路徑。裁切多幀、單幀來源及 `convert` 不會產生這份 JSON。

```bash
./MTKCarbon trim input.pvrcbn --frame 30 -o frame30.pvrcbn
jq '.regions | {init, frame_roi, shader_roi, teardown, roi_submit_uids}' frame30.json
```

`source` 記錄輸入檔、總幀數、從 0 起算的目標幀和選取的 draw。`output` 記錄輸出檔、檔案雜湊及回放的 RGBA8 雜湊。`regions` 中的 `first_uid`、`last_uid` 是**輸出錄檔**的 Carbon UID，含兩端。可用原廠 `PVRCarbonToTxt --format=csv --export-arguments=0` 匯出 API，依第一欄 UID 篩選。內部封包會占用 UID，所以 CSV 行號可能不同。空區段使用 `null`。

| 區段 | Vulkan | GLES |
|---|---|---|
| `init` | 從建立 instance 到狀態還原結束。UID 0 是容器寫入的 instance manifest，第一筆 API 的 UID 為 1。 | 保留的前置封包與跨幀 buffer 還原。先前的 swap 已去除。 |
| `frame_roi` | 還原完成後的第一筆封包至 `vkQueuePresentKHR`，包含呈現所需的搬移。 | 所選幀的保留封包，至 `eglSwapBuffers`。 |
| `shader_roi` | Frame ROI 內第一筆至最後一筆 `vkCmdDraw*` 或 `vkCmdDispatch*`。 | Frame ROI 內第一筆至最後一筆 draw 或 dispatch，包含 indirect。設定色彩輸出位置的 `glDrawBuffers` 不計入。 |
| `teardown` | present 後的收尾封包。 | swap 後保留的清理封包。 |

為了相容既有分析工具，`schema_version` 維持 1，`regions.roi` 與 `regions.frame_roi` 內容相同。Shader ROI 是 Frame ROI 的子區間。選取部分 draw 時，以實際寫入的指令和重新編號的 UID 為準。沒有 draw 或 dispatch 時，`shader_roi` 為 `null`。只有一筆時，起點和終點相同。

`shader_roi.first_record` 和 `last_record` 是首尾 API 名稱。`record_count` 是兩個 UID 間的封包總數，包含首尾以及中間的狀態設定、同步、傳輸和內部封包。`recorded_draws` 和 `recorded_dispatches` 分別計算錄下的繪製與運算呼叫次數。

| 單幀輸出範例 | Frame ROI UID | Shader ROI UID | 第一筆與最後一筆 |
|---|---|---|---|
| Aztec Normal 第 30 幀 | 76826–81224 | 76839–81217 | 皆為 `vkCmdDrawIndexed` |
| Manhattan 3.1 第 30 幀 | 213489–221610 | 213661–221587 | `glDrawElements` 至 `glDrawArrays` |

Vulkan 的 `regions.basis` 說明分界依據。Aztec 直接裁切另以 `regions.source_roi` 標記**原始檔**的 UID 範圍，`regions.checkpoint_bytes` 是跨幀資料的位元組數。第 30 幀原始 UID 為 181016–185414，輸出 ROI 為 76826–81224，含 788 次 draw、5 次 dispatch 與 4 次提交。第 0 幀使用第一個未標記為 setup 的 API 作為 ROI 起點，錄製器後續穿插的 setup 封包也占用 UID。

其他使用 GFXReconstruct 的 Vulkan 路徑中，錄製層在同一 stdout 串流記錄各封包及狀態標記。缺少必要標記、標記次序有誤或封包數與回放不符時，裁切失敗並保留既有檔案。選取第 0 幀且沒有狀態快照時，以首次 `vkCreateDevice` 完成作為啟動區結尾。GLES 第 0 幀以首次綁定 context 的 `eglMakeCurrent` 完成為界，沒有綁定記錄時從檔頭開始。

這些 UID 依輸出錄檔的封包順序排列，無法直接代表 GPU 執行時間。Vulkan 的 command buffer 可能在 Init 錄製、在 Frame ROI 才提交，也可能重複提交。`roi_submit_uids` 列出 Frame ROI 的提交位置。分析 GPU 工作量時，請一併追蹤 command buffer、提交順序與 GPU counter。不要用第一筆 draw 或 acquire 推斷 Frame ROI 的起點。

## 工具安裝

先完成[主程式建置](../README.md)。本次單幀裁切與 UID 驗證使用 Linux x86-64、Mesa lavapipe 26.2.2、支援 `VK_EXT_headless_surface` 的 Vulkan ICD 和單一軟體執行緒測試。`VK_DRIVER_FILES` 應指向本機 ICD。相依工具可安裝在系統或指定目錄。以下示範使用 Debian 12 的 amd64 套件，另需 liblz4、X11 及 XCB 等執行庫。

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
- 使用 GFXReconstruct 的 Vulkan 後端在起始幀恢復狀態，先驗證完整幀再篩選 draw。暫存 `.gfxr` 僅供內部使用。多佇列繪製順序不明、跨選取邊界重用同一段命令、裝置產生命令、無法解碼的 pNext 或超出範圍時會拒絕。可處理的 Vulkan 呼叫受 [full 播放器](FORMAT.md)限制。
- GLES 支援單 context、單 pbuffer、內嵌及外部資料，context 可跨執行緒。以 `eglSwapBuffers` 分幀。輸出保留資源和狀態，檔案不一定縮小。尚未支援 pixel pack buffer 或純運算讀回裁切。

```bash
python3 tests/verify_trim.py "$tools/trim"
python3 tests/verify_draw.py --gfx-root "$GFXROOT" -o "$tools/draw.json"
bash tests/trim_gles.c
```
