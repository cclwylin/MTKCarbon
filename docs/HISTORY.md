# 早期試驗與原始程式協助模式

本頁保留最初的單幀測試和整合方式。請參閱 [目前支援的模式與驗證結果](../README.md)。


Linux x86-64 上的 Vulkan 錄製、回放和 `.pvrcbn` 格式研究工具。已在 Debian 13、Mesa lavapipe 25.0.7、PVRCarbon 2026 R2（0.17，26.2@4801535a0756）驗證。支援範圍以本次測過的呼叫序列為準。尚未完整解出原廠格式，沒有驗證 Android、其他 ABI 或任意 Vulkan 程式。

## 可以獨立做什麼

`MTKCarbon record` 用自己的 Vulkan layer 取得實際參數，重新建立資源和呼叫序列並寫入 ZIP。無需原廠錄檔或工具。`MTKCarbon play` 讀入支援的原廠或自製錄檔並重新提交 Vulkan 工作，無需執行原始程式。錄製會簡化上傳方式、裝置資訊和同步，目標是重現這些測項的輸出。

| 已驗證工作 | 原廠錄 → MTK 播 | MTK 錄 → 原廠播 | 驗證方式 |
|---|---:|---:|---|
| dEQP `api.fill_and_update_buffer` | 72/72 | 72/72 | 依 CTS 程式計算預期值，逐 byte 比對緩衝區 |
| Sascha `computeheadless` | 1/1 | 1/1 | 32 個 Fibonacci 結果 |
| Sascha `triangle` | 1/1 | 1/1 | 首幀 160×90，共 57,600 個 RGBA bytes |
| vkmark `clear` | 1/1 | 1/1 | 160×90 RGBA8 清屏色，含 alpha |

合計 **75 個測項、150 次跨工具回放**。見 [148 筆基本回歸](../reports/regression.json) 和 [triangle 回歸](../reports/triangle.json)。後一份只把正常繪圖的兩個跨工具方向計入總數，另列 MTK 自播、空繪圖和差分測試。原廠端透過實際截圖或測試層讀回 Vulkan 緩衝區，成功載入檔案本身不算通過。

dEQP 限預設佇列的 suballocation、suballocation_bind_offset、dedicated_alloc 各 24 例，未涵蓋裝置位址及獨立傳輸佇列。一般 transfer 另有 copy、update、多次提交及部分已映射記憶體支援。compute 和 triangle 僅接受指定版本的 GLSL SPIR-V。triangle 依賴特定裝置查詢結果、單一繪圖、三個頂點、三個索引或零索引與 192 bytes 矩陣。vkmark 限單幀 clear。多幀、任意管線、任意 shader、完整 pNext 與跨佇列同步都未實作。錄製層僅攔截部分 API，請勿把成功產檔視為完整擷取。

## 建置與快速測試

需要 Python 3.11 以上（實測 3.12）、C11、C++17、GNU Make、Vulkan headers 與 loader、Mesa lavapipe。在 Debian 上可用 `build-essential libvulkan-dev mesa-vulkan-drivers python3-venv`。請在此專案根目錄執行。若系統有多張卡，將 `VK_DRIVER_FILES` 設為該機器的 lavapipe ICD JSON 絕對路徑。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
make -j3
make test
./MTKCarbon record -o demo.pvrcbn -- ./examples/fill 0x11223344 64
./MTKCarbon inspect demo.pvrcbn --calls
./MTKCarbon play demo.pvrcbn -o demo.bin
./MTKCarbon play examples/triangle.pvrcbn -o triangle.rgba
./MTKCarbon play examples/no_draw.pvrcbn -o no_draw.rgba
```

錄製與回放輸出請使用新路徑。fill 範例預期讀回 256 bytes，以 `44 33 22 11` 重複 64 次。多個 buffer 會存成目錄下的編號檔案。`inspect` 提供部分指令的候選位置及參數，不保證涵蓋全部呼叫。使用原廠預設 Zstandard 壓縮時需要 `zstandard`。

兩份 triangle 解壓後的 calls part 只差一個 byte。`examples/` 另有 `clear.pvrcbn`、`computeheadless.pvrcbn`、`fill.pvrcbn`。五份範例均由 MTKCarbon 獨立錄製。triangle 與 computeheadless 含 Sascha Willems 的編譯著色器，見 [MIT 授權](../examples/SaschaWillems-LICENSE.md)。不包含原廠工具、原廠擷取檔、完整 benchmark 原始碼或大型素材。

## Sascha 的 101 個範例

[失敗隔離重跑](../reports/blocked.json) · [逐指令匯出比對](../reports/operands.json)

固定版本 `4415c09b08f3042d12c018944cc6641e1cca07d3` 共 101 例，已全部編譯並嘗試原廠錄製。使用有原始碼協助的 `sascha` 子命令，原始程式仍負責建立管線、資源、同步及提交。播放時從錄檔讀取並核對或套用支援的繪圖參數。錄製時保留基準檔的其他資料，只重寫允許修改的參數。此表與獨立回放測試有重疊。

| 結果 | 全部 101 例 | [73 例子集](../tests/sascha_subset73.txt) |
|---|---:|---:|
| 兩方向首幀 RGB 都與對照完全一致 | 89 | 70 |
| 無 present，只比對支援的指令 | 2 | 2 |
| 無法建立原廠對照 | 10 | 1 |

* 原廠錄製方向比較原廠自播與 MTK 執行時的畫面。反向比較 MTK 錄製時的真實畫面與原廠回放新檔。每次 160×90，逐一比較 43,200 個 RGB bytes。未比 alpha 或後續幀。一般重錄的 `changed_commands` 皆為 0，不能由這個數字推論可獨立建立整個場景。`computecullandlod` 原廠重播曾有逐次差異，表中列本輪結果。
* `computeheadless`、`renderheadless` 無 present。另有單獨驗證 compute 的讀回。子集的 73 例以 `.rdc` 檔名對應樣本，實驗重新建置並錄製，沒有轉換這些 `.rdc`。
* `conservativeraster`、`descriptorheap`、`descriptorheapuntyped`、`deviceaddresscommands`、`fragmentshaderbarycentrics`、`variablerateshading` 在此 ICD 上原生執行即缺少擴充。
* 另四例原生渲染正常。`hostimagecopy` 在原廠錄製時 SIGSEGV，匯出停在 `vkCopyMemoryToImageEXT`。原廠回放 `descriptorbuffer` 時第 241 筆 `vkGetDescriptorSetLayoutSizeEXT` 回報 Unimplemented。`raytracinggltf` 及 `raytracingtextures` 於原廠回放時 SIGSEGV。這些結果只定位失敗階段，未判定是工具或驅動實作缺陷。
* 另以原廠文字匯出核對 94 份含支援命令的錄檔，重寫前後共核對同一組 2,977 筆參數。此項不要求回放成功，故包含三份原廠回放失敗的錄檔。差分實驗另將 triangle 的索引數改成 0，兩邊播放器都從新檔得到純背景。

## 其他 benchmark 的原始碼驗證

* InVitro2、Solar Bay V4、Helios V6 RT / CS / FS 使用原始程式、對應素材及基準錄檔。五項均逐 byte 比對程式輸出及原廠回放讀回。InVitro2 第 288 幀另將第 151 筆 `vkCmdDraw.vertexCount` 從 201258 改為 0，畫面確實改變，MTK 與原廠播放修改後錄檔的讀回相同。為了用軟體渲染做功能驗證，部分場景有縮小解析度、修改著色器邊界或調整工作群組。不能用這些執行時間評估效能。
* [SNL Aster Basin v3.1](../reports/regression-snl.json) 另用 `snl` 子命令核對 374 筆 draw/dispatch，還原或更新映射記憶體。播放時原程式設定為 29.25 秒，套回 29 秒錄檔的 75 筆輸入。反向以同一份基準檔重寫 79 筆映射資料，清空最終畫面的讀回區，再由原廠重繪 29.25 秒的畫面。各與未錄製的相應時間點相比，43,200 個 RGB bytes 中差異皆為 0。換鏡頭或資源配置後需要相應基準檔。

以上兩類 benchmark 依賴同版本場景執行檔及原始錄檔中的資源配置，未計入 150 次獨立回放。

## 進一步使用

見 [復現指令](../docs/TESTING.md) 與 [檔案格式及偏移實驗](../docs/FORMAT.md)。請只使用可信的本機可執行檔和錄檔。測試程式會執行 Vulkan 工作，原廠錄檔和差分輸出可能包含主機路徑與記憶體內容。分享前需自行檢查。
