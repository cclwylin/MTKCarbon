# 用 Mesa 檢查原廠回放結果

此測試層可直接讀出原廠 PVRCarbonPlayer 在 lavapipe 上執行後的 buffer。只用於本專案 writer 產生的單一 buffer 測項。每次執行使用一個 Vulkan instance 和 device，在 offset 0 綁定可由主機直接讀取的 coherent memory，等到 queue idle 並解除映射後才銷毀 buffer。測試層會在銷毀前映射一次，寫出原始位元組。

在 Linux 安裝 C++17 編譯器、make、Vulkan 開發標頭與 Mesa lavapipe，將 PVRCarbonPlayer 加到 PATH。在專案根目錄執行下列指令。按實際安裝位置調整 lavapipe 的 JSON 路徑，將 `compute.pvrcbn` 指向本專案錄製的 Sascha computeheadless。

```sh
make -C tests/observe
VK_DRIVER_FILES=/usr/share/vulkan/icd.d/lvp_icd.x86_64.json \
VK_LAYER_PATH="$PWD/tests/observe" \
VK_INSTANCE_LAYERS=VK_LAYER_PVRC_observe \
PVRC_OBSERVE="$PWD/result.bin" PVRC_OBSERVE_SIZE=128 \
PVRCarbonPlayer --offscreen compute.pvrcbn
python3 - <<'PY'
from pathlib import Path
import struct
fib = [0, 1]
while len(fib) < 32:
    fib.append(fib[-1] + fib[-2])
assert Path('result.bin').read_bytes() == struct.pack('<32I', *fib)
PY
```

`PVRC_OBSERVE` 必須使用尚未存在的新檔名。指定的 `PVRC_OBSERVE_SIZE` 要等於 buffer 的 byte 數，最多 65536。dEQP 的 first、second、update 通常為 256，whole 為 257。每次測試都要讀回檔案並比對預期值，單看原廠播放器的結束碼無法確認資料正確。完成後可執行 `make -C tests/observe clean`。
