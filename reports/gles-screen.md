# dEQP GLES 原生追加抽測

依照[第一輪分組](gles-coverage.md)檢查 137 組，先排除第一輪已嘗試的 432 個名稱。在仍有未測案例的 128 組中，另外選出 5,859 個名稱，取得 4,890 筆完整 QPA 結果。其餘 9 組已無新名稱。

本輪有 3,079 個案例通過且程序正常退出，分布於 109 組。其中 16 組在第一輪的相同尺寸下沒有通過案例。兩輪合計 3,444 個不同案例在 122 組中通過。此處只統計原生 160×90 測試，不包含其他尺寸的重測。沒有執行錄製、回放或影像比對。

| 模組 | 新選取 | 完整 QPA | Pass | 僅 QPA Pass | NotSupported | Fail |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| dEQP-GLES2 | 1,619 | 1,325 | 830 | 162 | 324 | 1 |
| dEQP-GLES3 | 2,609 | 2,169 | 1,404 | 313 | 339 | 71 |
| dEQP-GLES31 | 1,631 | 1,396 | 845 | 403 | 147 | 1 |
| 合計 | 5,859 | 4,890 | 3,079 | 878 | 810 | 73 |

本輪所有狀態為 `CompatibilityWarning` 44、`Fail` 73、`InternalError` 1、`Interrupted` 132、`NotReached` 837、`NotSupported` 810、`Pass` 3,079、`PassAbnormalExit` 878、`QualityWarning` 5。
批次程序結束狀態為 `exit 0` 200、`exit 1` 6、`timeout` 135。

只在 QPA 回報 Pass 且程序以 0 退出時計為通過。批次中有 3,063 個案例符合此條件。若整組沒有符合條件的案例，但有程序異常結束前取得的 QPA Pass，就依目錄順序選第一個這類案例，獨立執行一次，限時 4 秒。共獨立重試 18 例，其中 16 例通過，已計入表中的 Pass。每一案例只計一次。獨立重試的程序結果另列在 CSV，不列入批次程序統計。

「僅 QPA Pass」表示該例回報 Pass，但所在程序逾時或以非零值退出，且沒有獨立通過的結果。這些結果在 CSV 標為 `PassAbnormalExit`。中斷表示有 QPA 開始標記但沒有完整結果。無開始標記表示尚未觀察到執行。其他完整結果的分類詳見逐例清單。

## 分組

第一輪沒有通過案例而本輪有通過案例的組為 `dEQP-GLES2.functional.rasterization`、`dEQP-GLES2.functional.polygon_offset`、`dEQP-GLES2.performance.shader`、`dEQP-GLES2.performance.compiler`、`dEQP-GLES2.stress.special_float`、`dEQP-GLES2.stress.draw`、`dEQP-GLES3.functional.rasterization`、`dEQP-GLES3.functional.occlusion_query`、`dEQP-GLES3.functional.multisample`、`dEQP-GLES3.functional.polygon_offset`、`dEQP-GLES3.performance.compiler`、`dEQP-GLES3.performance.buffer`、`dEQP-GLES3.performance.depth`、`dEQP-GLES3.stress.special_float`、`dEQP-GLES3.stress.draw`、`dEQP-GLES31.functional.tessellation_geometry_interaction`。

兩輪均未觀察到通過案例的組為 `dEQP-GLES2.functional.multisampled_render_to_texture`、`dEQP-GLES2.functional.multisample`、`dEQP-GLES2.functional.clipping`、`dEQP-GLES2.functional.flush_finish`、`dEQP-GLES2.functional.debug_marker`、`dEQP-GLES2.accuracy.interpolation`、`dEQP-GLES2.accuracy.texture`、`dEQP-GLES2.stress.memory`、`dEQP-GLES3.functional.samplers`、`dEQP-GLES3.functional.clipping`、`dEQP-GLES3.functional.flush_finish`、`dEQP-GLES3.accuracy.interpolation`、`dEQP-GLES3.accuracy.texture`、`dEQP-GLES3.stress.memory`、`dEQP-GLES31.stress.tessellation_geometry_interaction`。抽測無法判定未執行的案例是否支援。

表中「首輪」表示已排除的案例數。其後各欄只統計本輪。

| 群組 | 目錄 | 首輪 | 新選取 | Pass | 僅 QPA Pass | Fail | NotSupported | 其他完整結果 | 中斷 | 無開始標記 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dEQP-GLES2.info | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.capability.limits | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.capability.extensions | 78 | 78 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.prerequisite | 3 | 1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.implementation_limits | 16 | 1 | 15 | 15 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.clip_control | 8 | 1 | 7 | 7 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.color_clear | 19 | 1 | 18 | 18 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.depth_stencil_clear | 11 | 1 | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.buffer | 49 | 1 | 48 | 48 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.light_amount | 19 | 1 | 18 | 18 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.multisampled_render_to_texture | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.shaders | 10,252 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.texture | 976 | 1 | 64 | 1 | 43 | 1 | 7 | 0 | 4 | 8 |
| dEQP-GLES2.functional.fragment_ops | 1,923 | 1 | 64 | 1 | 57 | 0 | 0 | 0 | 4 | 2 |
| dEQP-GLES2.functional.fbo | 711 | 1 | 64 | 55 | 0 | 0 | 9 | 0 | 0 | 0 |
| dEQP-GLES2.functional.vertex_arrays | 571 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.shader_api | 38 | 1 | 37 | 37 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.negative_api | 246 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.rasterization | 52 | 1 | 51 | 2 | 0 | 0 | 49 | 0 | 0 | 0 |
| dEQP-GLES2.functional.attribute_location | 57 | 1 | 56 | 56 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.multisample | 16 | 1 | 15 | 0 | 0 | 0 | 15 | 0 | 0 | 0 |
| dEQP-GLES2.functional.uniform_api | 1,267 | 1 | 64 | 24 | 39 | 0 | 0 | 0 | 1 | 0 |
| dEQP-GLES2.functional.read_pixels | 8 | 1 | 7 | 7 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.depth_range | 28 | 1 | 27 | 27 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.dither | 20 | 1 | 19 | 19 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.state_query | 396 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.clipping | 602 | 1 | 64 | 0 | 0 | 0 | 64 | 0 | 0 | 0 |
| dEQP-GLES2.functional.polygon_offset | 14 | 1 | 13 | 7 | 0 | 0 | 6 | 0 | 0 | 0 |
| dEQP-GLES2.functional.draw | 101 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.flush_finish | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 4 | 0 |
| dEQP-GLES2.functional.default_vertex_attrib | 40 | 1 | 39 | 39 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.lifetime | 33 | 1 | 32 | 32 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.functional.debug_marker | 3 | 1 | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 |
| dEQP-GLES2.accuracy.interpolation | 32 | 1 | 31 | 0 | 0 | 0 | 31 | 0 | 0 | 0 |
| dEQP-GLES2.accuracy.texture | 164 | 1 | 64 | 0 | 0 | 0 | 64 | 0 | 0 | 0 |
| dEQP-GLES2.performance.blend | 13 | 1 | 12 | 1 | 0 | 0 | 0 | 0 | 4 | 7 |
| dEQP-GLES2.performance.texture | 200 | 1 | 64 | 1 | 1 | 0 | 0 | 0 | 4 | 58 |
| dEQP-GLES2.performance.shader | 856 | 1 | 64 | 1 | 0 | 0 | 0 | 0 | 4 | 59 |
| dEQP-GLES2.performance.compiler | 368 | 1 | 64 | 1 | 0 | 0 | 0 | 0 | 4 | 59 |
| dEQP-GLES2.performance.api | 346 | 1 | 64 | 1 | 5 | 0 | 0 | 0 | 4 | 54 |
| dEQP-GLES2.stress.memory | 80 | 1 | 64 | 0 | 0 | 0 | 64 | 0 | 0 | 0 |
| dEQP-GLES2.stress.long | 28 | 1 | 27 | 1 | 13 | 0 | 0 | 0 | 4 | 9 |
| dEQP-GLES2.stress.special_float | 21 | 1 | 20 | 2 | 4 | 0 | 13 | 0 | 1 | 0 |
| dEQP-GLES2.stress.vertex_arrays | 116 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES2.stress.draw | 22 | 1 | 21 | 13 | 0 | 0 | 0 | 8 | 0 | 0 |
| dEQP-GLES3.info | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.prerequisite | 3 | 1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.implementation_limits | 49 | 1 | 48 | 48 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.color_clear | 19 | 1 | 18 | 18 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.depth_stencil_clear | 11 | 1 | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.buffer | 695 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.shaders | 21,931 | 1 | 64 | 22 | 41 | 0 | 0 | 0 | 1 | 0 |
| dEQP-GLES3.functional.texture | 5,901 | 1 | 64 | 35 | 11 | 0 | 15 | 2 | 1 | 0 |
| dEQP-GLES3.functional.fragment_ops | 3,176 | 1 | 64 | 2 | 58 | 0 | 0 | 0 | 3 | 1 |
| dEQP-GLES3.functional.fbo | 2,077 | 1 | 64 | 15 | 45 | 0 | 4 | 0 | 0 | 0 |
| dEQP-GLES3.functional.vertex_arrays | 1,005 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.ubo | 2,357 | 1 | 64 | 11 | 40 | 0 | 0 | 0 | 3 | 10 |
| dEQP-GLES3.functional.uniform_api | 2,182 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.attribute_location | 298 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.fragment_out | 940 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.samplers | 42 | 1 | 41 | 0 | 0 | 40 | 0 | 0 | 1 | 0 |
| dEQP-GLES3.functional.pbo | 54 | 1 | 53 | 53 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.rasterization | 108 | 1 | 64 | 27 | 0 | 0 | 34 | 3 | 0 | 0 |
| dEQP-GLES3.functional.occlusion_query | 62 | 1 | 61 | 1 | 29 | 31 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.vertex_array_objects | 10 | 1 | 9 | 9 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.primitive_restart | 504 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.instanced | 45 | 1 | 44 | 44 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.rasterizer_discard | 51 | 1 | 50 | 50 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.transform_feedback | 1,320 | 1 | 64 | 13 | 39 | 0 | 5 | 0 | 3 | 4 |
| dEQP-GLES3.functional.fence_sync | 10 | 1 | 9 | 9 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.shader_api | 52 | 1 | 51 | 51 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.negative_api | 316 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.multisample | 64 | 1 | 63 | 32 | 0 | 0 | 31 | 0 | 0 | 0 |
| dEQP-GLES3.functional.read_pixels | 48 | 1 | 47 | 47 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.dither | 20 | 1 | 19 | 19 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.state_query | 952 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.clipping | 602 | 1 | 64 | 0 | 0 | 0 | 64 | 0 | 0 | 0 |
| dEQP-GLES3.functional.polygon_offset | 28 | 1 | 27 | 21 | 0 | 0 | 6 | 0 | 0 | 0 |
| dEQP-GLES3.functional.draw | 324 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.flush_finish | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 4 | 0 |
| dEQP-GLES3.functional.default_vertex_attrib | 80 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.lifetime | 58 | 1 | 57 | 57 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.default_vertex_array_object | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.functional.draw_buffers_indexed | 76 | 1 | 64 | 52 | 11 | 0 | 0 | 0 | 1 | 0 |
| dEQP-GLES3.accuracy.interpolation | 32 | 1 | 31 | 0 | 0 | 0 | 31 | 0 | 0 | 0 |
| dEQP-GLES3.accuracy.texture | 188 | 1 | 64 | 0 | 0 | 0 | 64 | 0 | 0 | 0 |
| dEQP-GLES3.performance.blend | 16 | 1 | 15 | 0 | 2 | 0 | 0 | 0 | 4 | 9 |
| dEQP-GLES3.performance.texture | 109 | 1 | 64 | 0 | 2 | 0 | 0 | 0 | 4 | 58 |
| dEQP-GLES3.performance.shader | 1,008 | 1 | 64 | 0 | 0 | 0 | 0 | 1 | 4 | 59 |
| dEQP-GLES3.performance.compiler | 370 | 1 | 64 | 1 | 0 | 0 | 0 | 0 | 4 | 59 |
| dEQP-GLES3.performance.api | 175 | 1 | 64 | 1 | 13 | 0 | 0 | 0 | 4 | 46 |
| dEQP-GLES3.performance.buffer | 447 | 1 | 64 | 1 | 0 | 0 | 0 | 0 | 4 | 59 |
| dEQP-GLES3.performance.depth | 56 | 1 | 55 | 1 | 0 | 0 | 0 | 0 | 4 | 50 |
| dEQP-GLES3.stress.memory | 80 | 1 | 64 | 0 | 0 | 0 | 64 | 0 | 0 | 0 |
| dEQP-GLES3.stress.occlusion_query | 4 | 1 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| dEQP-GLES3.stress.fence_sync | 6 | 1 | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.stress.long | 28 | 1 | 27 | 1 | 16 | 0 | 0 | 0 | 4 | 6 |
| dEQP-GLES3.stress.special_float | 31 | 1 | 30 | 6 | 2 | 0 | 21 | 0 | 1 | 0 |
| dEQP-GLES3.stress.draw | 74 | 1 | 64 | 28 | 0 | 0 | 0 | 36 | 0 | 0 |
| dEQP-GLES3.stress.vertex_arrays | 154 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.stress.long_shaders | 8 | 1 | 7 | 7 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES3.stress.long_running_shaders | 32 | 1 | 31 | 1 | 4 | 0 | 0 | 0 | 4 | 22 |
| dEQP-GLES31.info | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.shaders | 7,574 | 1 | 64 | 38 | 23 | 1 | 1 | 0 | 1 | 0 |
| dEQP-GLES31.functional.compute | 195 | 195 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.draw_indirect | 221 | 1 | 64 | 19 | 38 | 0 | 5 | 0 | 2 | 0 |
| dEQP-GLES31.functional.tessellation | 406 | 1 | 64 | 40 | 0 | 0 | 24 | 0 | 0 | 0 |
| dEQP-GLES31.functional.ssbo | 2,061 | 1 | 64 | 33 | 30 | 0 | 0 | 0 | 1 | 0 |
| dEQP-GLES31.functional.ubo | 837 | 1 | 64 | 1 | 29 | 0 | 0 | 0 | 4 | 30 |
| dEQP-GLES31.functional.image_load_store | 747 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.atomic_counter | 298 | 1 | 64 | 1 | 27 | 0 | 0 | 0 | 4 | 32 |
| dEQP-GLES31.functional.stencil_texturing | 14 | 1 | 13 | 13 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.texture | 2,593 | 1 | 64 | 5 | 27 | 0 | 17 | 0 | 3 | 12 |
| dEQP-GLES31.functional.state_query | 1,331 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.multisample | 8 | 1 | 7 | 0 | 0 | 0 | 7 | 0 | 0 | 0 |
| dEQP-GLES31.functional.synchronization | 104 | 1 | 64 | 1 | 28 | 0 | 0 | 0 | 4 | 31 |
| dEQP-GLES31.functional.geometry_shading | 207 | 1 | 64 | 37 | 0 | 0 | 27 | 0 | 0 | 0 |
| dEQP-GLES31.functional.sample_shading | 28 | 1 | 27 | 17 | 0 | 0 | 10 | 0 | 0 | 0 |
| dEQP-GLES31.functional.vertex_attribute_binding | 31 | 1 | 30 | 30 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.program_uniform | 1,014 | 1 | 64 | 29 | 21 | 0 | 0 | 0 | 2 | 12 |
| dEQP-GLES31.functional.blend_equation_advanced | 102 | 1 | 64 | 3 | 59 | 0 | 0 | 0 | 2 | 0 |
| dEQP-GLES31.functional.separate_shader | 263 | 1 | 64 | 1 | 14 | 0 | 0 | 0 | 4 | 45 |
| dEQP-GLES31.functional.uniform_location | 360 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.tessellation_geometry_interaction | 31 | 1 | 30 | 12 | 0 | 0 | 18 | 0 | 0 | 0 |
| dEQP-GLES31.functional.debug | 1,619 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.fbo | 118 | 1 | 64 | 1 | 61 | 0 | 1 | 0 | 1 | 0 |
| dEQP-GLES31.functional.program_interface_query | 4,749 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.layout_binding | 168 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.primitive_bounding_box | 227 | 1 | 64 | 25 | 8 | 0 | 30 | 0 | 1 | 0 |
| dEQP-GLES31.functional.android_extension_pack | 56 | 1 | 55 | 55 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.copy_image | 12,395 | 1 | 64 | 1 | 27 | 0 | 0 | 0 | 4 | 32 |
| dEQP-GLES31.functional.default_vertex_array_object | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.functional.srgb_texture_decode | 21 | 1 | 20 | 1 | 11 | 0 | 0 | 0 | 4 | 4 |
| dEQP-GLES31.functional.draw_base_vertex | 114 | 1 | 64 | 64 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.stress.draw_indirect | 23 | 1 | 22 | 22 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.stress.vertex_attribute_binding | 13 | 1 | 12 | 12 | 0 | 0 | 0 | 0 | 0 | 0 |
| dEQP-GLES31.stress.tessellation_geometry_interaction | 8 | 1 | 7 | 0 | 0 | 0 | 7 | 0 | 0 | 0 |

## 重現方式

採用 Mesa llvmpipe、surfaceless EGL、160×90 pbuffer、RGBA8888 D24 S8。兩個工作程序各用 `LP_NUM_THREADS=1`，每個程序虛擬記憶體上限 1.5 GiB，單檔上限 32 MiB。關閉 core dump、影像與著色器原始碼日誌。

使用與[原生基線](gles-coverage.json)相同的三個執行檔，修訂版為 `5a753600d05655bbd0284675ef50f7ed062106a7`，執行前核對 SHA-256。從各組尚未測試的目錄中，按順序等分後取每段中點，至多選 64 個，較少時全部選入。先取每四個中的首個，限時 2 秒。其餘一批限時 4 秒。將兩批沒有開始標記的案例依目錄順序交替分為兩批，各限時 3 秒。若前四批都沒有完整結果，從仍無開始標記的案例中選目錄順序最早的一個，單獨給予 12 秒。批次不重跑已有開始標記的案例。不同機器及負載可能改變完成數。

[逐例 CSV.gz](gles-screen.csv.gz) 每個新選取的案例只有一列。`index_0` 是原始群組中從零起算的索引。`native` 是本輪分類，`qpa` 在沒有完整狀態時以 Interrupted 或 NotReached 標示。`batch_0` 與 `batch_exit` 是最後一次提交的批次編號與結束狀態，`initial_batch_exit` 保留第一次提交的程序結果。獨立重試若有執行，結果列在 `isolated_*` 欄。

在專案根目錄執行下列指令。需要 Linux、Python 3、util-linux 的 prlimit 及 Mesa EGL、GLESv2。使用新的輸出目錄，若已有符合的模組目錄可省略下載。

```bash
python3 tests/get_gles_suite.py "$SUITE"
python3 tests/gles_screen.py "$SUITE" "$WORK"
```
