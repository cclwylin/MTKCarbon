# dEQP GLES 原生重測

沿用 [分組實測](gles-coverage.md) 的程式、Mesa 軟體繪圖與單執行緒設定。這次重測保留先前的失敗和逾時紀錄，僅執行原生測試。沒有將這些結果併入錄放一致性統計。

## 160×90 的時間限制

第一次以每例 45 秒重跑原先的 5 個逾時及 1 個內部錯誤。仍逾時的 2 例再以每例 150 秒重跑。表中秒數是實際執行時間，受同機其他工作影響。[完整結果](gles-recheck.json) 保留 QPA 回報值與每次狀態。

| 測項 | 原始狀態 | 45 秒 | 150 秒 |
|---|---|---|---|
| `dEQP-GLES2.functional.flush_finish.wait` | Timeout | Timeout（45.1 秒） | Pass（44.7 秒） |
| `dEQP-GLES2.performance.shader.operator.binary_operator.add.vertex.lowp_float` | InternalError | Pass（2.6 秒） | 未再執行 |
| `dEQP-GLES2.performance.compiler.valid_shader.lighting.directional_1_lights_vertex` | Timeout | Pass（29.9 秒） | 未再執行 |
| `dEQP-GLES3.performance.compiler.valid_shader.lighting.directional_1_lights_vertex` | Timeout | Timeout（45.2 秒） | Pass（9.9 秒） |
| `dEQP-GLES3.performance.buffer.data_upload.reference.memcpy_small_buffers` | Timeout | Pass（43.9 秒） | 未再執行 |
| `dEQP-GLES3.performance.depth.cull_efficiency.workload.workload_texture` | Timeout | Pass（10.2 秒） | 未再執行 |

## 256×256 的 4× MSAA

兩項多重取樣測試在 llvmpipe 的 256×256 離屏緩衝區失敗，改為 512×512 仍失敗。GLES2 的 `MESA_DEBUG=context` 記錄顯示 `glReadPixels(no readbuffer)` 產生 `GL_INVALID_OPERATION`，之後 dEQP 在檢查 `glViewport` 時讀到該錯誤。改以 Mesa Zink 經 Vulkan lavapipe 執行 256×256、4× MSAA，兩例的 QPA 皆為 Pass。這是另一條繪圖路徑的結果。

- `dEQP-GLES2.functional.multisample.num_samples_polygon`
- `dEQP-GLES3.functional.multisample.default_framebuffer.num_samples_polygon`

## 重現

使用 [GLES 離屏測試](gles-suite.md) 的 dEQP 套件，安裝 Mesa Zink 並選用 lavapipe 的 Vulkan ICD。將 `SUITE` 指向含 `gles2/`、`gles3/`、`gles31/` 的目錄。預設每例 45 秒，另一輪僅重測先前逾時的兩例。輸出為每行一筆 JSON。

```sh
python3 tests/gles_recheck.py "$SUITE"
python3 tests/gles_recheck.py "$SUITE" --timeout 150 \
    --case dEQP-GLES2.functional.flush_finish.wait \
    --case dEQP-GLES3.performance.compiler.valid_shader.lighting.directional_1_lights_vertex
```
