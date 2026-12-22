"""Check readback layout and byte boundaries independently of the pixels."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from gles_coverage import (
    cross_environment, direct_regions_match, invoke, probe_limits, replay_regions,
    typed_layout, vendor_ssbo,
)


class ShaderEnvironmentTests(unittest.TestCase):
    def test_large_indirect_memory_budgets_are_stage_specific(self):
        case = ("dEQP-GLES31.functional.draw_indirect.compute_interop.large."
                "drawelements_separate_grid_1200x1200_drawcount_1")
        control = case.replace(".large.", ".other.")
        with TemporaryDirectory() as tmp, patch("gles_coverage.subprocess.Popen") as launch:
            for name in (case, control):
                for stage in ("observed", "mtk_record", "mtk_play", "pvr_record", "pvr_play"):
                    filename = stage + ".log"
                    with self.subTest(name=name, stage=stage):
                        vendor = stage == "pvr_record"
                        rss = 1024 if name == case and vendor else 768
                        self.assertEqual(probe_limits(name, filename), (32, rss, 128))
                        env = {"PVRCARBON_filename": "test"} if vendor else {}
                        invoke(Path(tmp), ["test"], env, 45, filename, case=name)
                        args = launch.call_args.args[0]
                        limit = 4096 if vendor else 1536
                        if name == case and stage == "pvr_play":
                            limit = 2048
                        self.assertIn(f"--as={limit << 20}", args)
                        self.assertEqual(f"--fsize={32 << 20}" in args, not vendor)

    def test_large_texture_budget_only_applies_to_recorders(self):
        name = "dEQP-GLES3.functional.texture.units.all_units.only_cube.8"
        default = (32, 768, 128)
        self.assertEqual(probe_limits(name, "pvr_record.log"), (32, 1536, 384))
        self.assertEqual(probe_limits(name, "mtk_record.log"), (128, 768, 128))
        for stage in ("observed", "mtk_play", "pvr_play", "native"):
            self.assertEqual(probe_limits(name, stage + ".log"), default)
        for api in ("pvr", "mtk"):
            self.assertEqual(probe_limits(name.replace(".units.", ".format."), api + "_record.log"),
                             default)

    def test_android_pack_preserves_native_capabilities(self):
        prefix = "dEQP-GLES31.functional.android_extension_pack."
        for case in ("extensions.ext_draw_buffers_indexed", "extensions.ext_primitive_bounding_box",
                     "shaders.es32.extension_directive.ext_primitive_bounding_box"):
            with self.subTest(case=case):
                env = cross_environment(prefix + case)
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)

    def test_negative_glsl_320_and_ssbo_probes_keep_native_extensions(self):
        for mode in ("callbacks", "log", "get_error"):
            prefix = f"dEQP-GLES31.functional.debug.negative_coverage.{mode}."
            for case in ("shader_directive.primitive_bounding_box", "shader_directive.accessing_bounding_box_type",
                         "ssbo_block.ssbo_block_interface_matching_tests", "ssbo_block.ssbo_using_shared_qualifier_tests",
                         "precise.precise_as_function_argument", "shader_storage.block_number_limits",
                         "advanced_blend.blend_qualifier_mismatch", "tessellation.invalid_primitive_mode"):
                env = cross_environment(prefix + case)
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
            for case in ("shader_directive.primitive_bounding_box_other", "shader_directive.geometry_shader",
                         "shader_storage.max_combined_block_number_limit", "ssbo_block.other"):
                self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + case))

    def test_negative_compute_link_keeps_native_extensions_only_for_that_probe(self):
        for mode in ("callbacks", "log", "get_error"):
            prefix = f"dEQP-GLES31.functional.debug.negative_coverage.{mode}.shader."
            with self.subTest(mode=mode):
                env = cross_environment(prefix + "link_compute_shader")
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
                self.assertNotIn("MTK_GLES_SHADER_PROBE", env)
                for other in ("compile_compute_shader", "link_program", "link_compute_shader_extra"):
                    self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + other))
                self.assertEqual(cross_environment(prefix + "link_program")["MTK_GLES_SHADER_PROBE"], "1")

    def test_negative_cube_array_checks_size_on_native_es_version(self):
        for mode in ("callbacks", "log", "get_error"):
            prefix = f"dEQP-GLES31.functional.debug.negative_coverage.{mode}.texture."
            env = cross_environment(prefix + "compressedteximage3d_invalid_width_height")
            self.assertEqual(env["MTK_GLES_TEXTURE_PROBE"], "compressedteximage3d")
            self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
            self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)

    def test_texture_cube_array_and_buffer_shaders_preserve_es32(self):
        prefix = "dEQP-GLES31.functional.texture."
        for case in ("format.unsized.alpha_cube_array_pot", "format.sized.cube_array.rgba32f_pot",
                     "format.buffer.r8_pot", "texture_buffer.render.as_vertex_array.buffer_size_512"):
            with self.subTest(case=case):
                env = cross_environment(prefix + case)
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
        for case in ("filtering.cube_array.formats.rgba8_nearest", "multisample.negative.texture_zero_sample_count"):
            self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + case))
        self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment("dEQP-GLES3.functional.texture.format.buffer"))

    def test_texture_gather_preserves_glsl_es_320(self):
        prefix = "dEQP-GLES31.functional.texture."
        for group in ("basic", "offset.min_required_offset", "offset_dynamic.implementation_offset",
                      "offsets.implementation_offset"):
            with self.subTest(group=group):
                env = cross_environment(prefix + f"gather.{group}.2d.rgba8.size_pot.clamp_to_edge_repeat")
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
        self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + "gather_other.basic"))

    def test_separate_shader_validation_keeps_native_extensions_only_for_es32(self):
        prefix = "dEQP-GLES31.functional.separate_shader."
        for case in ("varying.missing_input", "io_blocks.mismatch_member_name"):
            with self.subTest(case=case):
                env = cross_environment(prefix + "validation.es32." + case)
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
                self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + "validation.es31." + case))
        self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + "pipeline.same_uniform_single_program"))

    def test_gles3_indexed_draw_buffer_queries_keep_native_extensions(self):
        prefix = "dEQP-GLES3.functional.state_query.indexed."
        cases = ["blend_isenabledi"] + [
            f"{state}_get{getter}i_v"
            for state in ("blend_func", "blend_equation", "blend_equation_advanced", "color_mask")
            for getter in ("integer", "integer64")
        ]
        for case in cases:
            with self.subTest(case=case):
                env = cross_environment(prefix + case)
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
                self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + case + "_other"))
        for case in ("uniform_buffer_binding", "transform_feedback_buffer_start_size",
                     "color_mask_getbooleani_v", "blend_getintegeri_v"):
            self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + case))

    def test_indexed_blend_needs_draw_buffer_extensions(self):
        prefix = "dEQP-GLES31.functional.state_query.indexed."
        for pname in ("blend_func", "blend_equation", "blend_equation_advanced"):
            env = cross_environment(prefix + pname + "_getbooleani_v")
            self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
        self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment(prefix + "sample_mask_value_getbooleani_v"))

    def test_glsl_320_keeps_native_extensions(self):
        prefix = "dEQP-GLES31.functional."
        for stage in ("geometry", "tess_control", "tess_eval", "compute"):
            env = cross_environment(prefix + "shaders.builtin_functions.common.abs.float_lowp_" + stage)
            self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
            self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
        for case in ("state_query.max_patch_vertices", "winding.triangles_ccw"):
            env = cross_environment(prefix + "tessellation." + case)
            self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
        for case in ("image_load_store.2d.store.rgba32f",
                     "synchronization.in_invocation.image_write_read",
                     "geometry_shading.query.max_geometry_input_components",
                     "tessellation_geometry_interaction.render.scatter.geometry_scatter_layers",
                     "sample_shading.min_sample_shading.multisample_texture_samples_2_color",
                     "fbo.color.texcubearray.rgba32i",
                     "program_interface_query.buffer_limited_query.resource_name_query",
                     "copy_image.non_compressed.viewclass_128_bits.rgba32f_rgba32f.texture2d_to_texture2d",
                     "blend_equation_advanced.basic.multiply"):
            env = cross_environment(prefix + case)
            self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
            self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
        compute = cross_environment(prefix + "compute.basic.empty")
        self.assertEqual(compute["MESA_GLES_VERSION_OVERRIDE"], "3.1")
        self.assertIn("MESA_EXTENSION_OVERRIDE", compute)
        self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment("dEQP-GLES3.functional.shaders.basic"))
        self.assertNotIn("MESA_EXTENSION_OVERRIDE", cross_environment("dEQP-GLES3.functional.draw_buffers_indexed.basic"))


class ReadRegionsTests(unittest.TestCase):
    def test_mixed_readback_keeps_native_config_and_selects_rgba8_for_vendor_only(self):
        import gles_record

        with TemporaryDirectory() as tmp, patch("gles_coverage.subprocess.run") as build:
            path = Path(tmp)
            native = vendor_ssbo(path, {"WATCH_RGBA8": "1"})
            self.assertNotIn(gles_record.LAYER, build.call_args.args[0])
            playback = vendor_ssbo(path, native, rgba8_egl="/host/libEGL.so.1")
            self.assertNotIn("MTK_GLES_RGBA8", native)
            self.assertNotEqual(native["LD_PRELOAD"], playback["LD_PRELOAD"])
            self.assertEqual(playback["WATCH_SSBO"], native["WATCH_SSBO"])
            self.assertEqual(playback["WATCH_RGBA8"], "1")
            self.assertEqual(playback["MTK_GLES_RGBA8"], "1")
            self.assertEqual(playback["MTK_GLES_D24S8"], "1")
            self.assertEqual(playback["MTK_GLES_EGL"], "/host/libEGL.so.1")
            command = build.call_args.args[0]
            self.assertLess(command.index(gles_record.LAYER), command.index("-l:libEGL.so.1"))

    def test_normalized_16_bit_read_requires_rectangle(self):
        self.assertEqual(typed_layout("readback 1403 92160 0 0 128 90"),
                         ([("1403", 92160)], [(0, 0, 128, 90)]))
        self.assertEqual(typed_layout("readback 1403 92160"), ([], []))

    def setUp(self):
        self.rects = [(1, 1, 2, 2), (0, 0, 1, 2)]
        self.full = [(0, 0, 4, 3), (0, 0, 2, 2)]
        self.src = [(1, 4, 3, 0x1908), (1, 2, 2, 0x80E1)]
        self.swaps = [(0, *s[1:]) for s in self.src]
        self.raw = bytes(range(64))

    def test_direct_needs_identical_rectangles_and_read_sources(self):
        match = direct_regions_match
        self.assertTrue(match(self.rects, self.rects, self.src, self.src))
        self.assertFalse(match([], [], [], []))
        self.assertFalse(match(self.rects, self.full, self.src, self.src))
        self.assertFalse(match(self.rects, self.rects, self.src, self.swaps))
        self.assertFalse(match(self.rects, self.rects, self.src, self.src[:1]))
        other = [(1, 5, 3, 0x1908), self.src[1]]
        self.assertFalse(match(self.rects, self.rects, self.src, other))

    def test_identical_invalid_sources_and_out_of_bounds_are_rejected(self):
        for rect, src in [((3, 1, 2, 1), self.src[0]), ((0, -1, 1, 1), self.src[0]),
                          ((0, 0, 0, 1), self.src[0]), ((0, 1, 1), self.src[0]),
                          (self.rects[0], (1, 4, 3, 0x1907)),
                          (self.rects[0], (1, 4, 4097, 0x1908)),
                          (self.rects[0], self.swaps[0])]:
            with self.subTest(rect=rect, src=src):
                self.assertFalse(direct_regions_match([rect], [rect], [src], [src]))
                self.assertIsNone(replay_regions(self.raw[:48], [rect], self.full[:1],
                                                 [src], self.swaps[:1]))

    def test_swap_observations_use_each_source_stride_and_offset(self):
        data = replay_regions(self.raw, self.rects, self.full, self.src, self.swaps)
        self.assertEqual(data, self.raw[20:28] + self.raw[36:44] +
                         self.raw[48:52] + self.raw[56:60])

    def test_no_truncated_or_extra_data_and_no_guessing_layout(self):
        for raw in (self.raw[:-1], self.raw + b"\x00"):
            self.assertIsNone(replay_regions(raw, self.rects, self.full, self.src, self.swaps))
        for rects, targets in [
            (self.full[:1], self.swaps), (self.full, self.src), (self.full, []),
            ([(1, 0, 4, 3), self.full[1]], self.swaps),
            (self.full, [(0, 4, 3, 0x80E1), self.swaps[1]]),
            (self.full, [(0, 3, 4, 0x1908), self.swaps[1]]),
        ]:
            with self.subTest(rects=rects, targets=targets):
                self.assertIsNone(replay_regions(self.raw, self.rects, rects, self.src, targets))
