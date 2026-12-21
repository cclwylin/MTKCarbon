"""Keep slow device-address probes bounded without dropping a pending suffix."""
import gzip
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import vk_all
from vk_groups import bda_layout, check_play_diagnostic, family, memory_tracking, probe
from vk_all_cross import MIB, RETRYABLE, isolated, needs_initialization, probe_allowance, retry_indices


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.args = SimpleNamespace(out=self.work, index=self.work, batch=32, retry_incomplete=False)
        self.names = [
            f"dEQP-VK.compute.case{i}" if i < 9 else
            f"dEQP-VK.binding_model.buffer_device_address.set3.depth3.case{i}"
            for i in range(25)
        ]
        self.info = {"families": {}, "counts": {}}
        for group, cases in (("compute", self.names[:9]), ("binding_model", self.names[9:])):
            self.info["counts"][group] = len(cases)
            self.info["families"][group] = dict(workloads=len(cases), workloads_cs_by_name=0, excluded={})
            (self.work / (group + ".gz")).write_bytes(gzip.compress("\n".join(cases).encode()))
        env = patch.dict(os.environ, MTK_DEQP_PAUSE=str(self.work / "pause"))
        env.start()
        self.addCleanup(env.stop)

    def test_bda_placement_is_scoped_and_splits_cross_batches(self):
        other = (0, "dEQP-VK.binding_model.other.case")
        bda = (1, "dEQP-VK.binding_model.buffer_device_address.misc.copy_struct")
        self.assertEqual(memory_tracking(bda[1]), "page_guard")
        self.assertEqual(memory_tracking(other[1]), "compare")
        for pair in ([other, bda], [bda, other]):
            self.assertEqual(vk_all.batch_length(pair, cross=True), 1)
            self.assertEqual(vk_all.batch_length(pair), 2)
        for cases, amber in (([other[1], bda[1]], False), ([bda[1]], True)):
            with self.assertRaisesRegex(ValueError, "dedicated BDA batch"):
                probe(self.args, self.work, cases, bda_placement=True, force_amber=amber)

    def test_bda_layout_requires_ordered_allocations_and_bound_queries(self):
        text = ("PVRCarbon|MTK BDA allocation 0 128\nMTK BDA query 0 64\n"
                "MTK BDA placement verified 1 allocations, 1 queries\n")
        layout = bda_layout(text)
        self.assertEqual(layout["allocations"], 1)
        self.assertNotEqual(layout, bda_layout(text.replace("64", "32")))
        for invalid in ("", text * 2, text.replace("0 128", "1 128"), text.replace("64", "128"),
                        text.replace("0 64", "1 0"), text.replace("1 queries", "0 queries")):
            with self.assertRaises(ValueError):
                bda_layout(invalid)

    def test_sparse_descriptor_trace_boundaries_are_native_only(self):
        prefix = "dEQP-VK.binding_model.descriptor_buffer."
        sparse = [(1, prefix + "sparse_binding_buffer.a"),
                  (2, prefix + "sparse_residency_buffer.b")]
        normal = [(0, prefix + "traditional_buffer.c")]
        self.assertEqual(vk_all.batch_length(normal + sparse), 1)
        self.assertEqual(vk_all.batch_length(sparse + normal), 2)
        self.assertEqual(vk_all.batch_length(sparse * 24), 32)
        self.assertEqual(vk_all.batch_length(sparse * 24 + normal, cross=True), 49)
        self.args.data = self.work
        self.args.deqp = self.work / "deqp-vk"
        with self.assertRaisesRegex(ValueError, "mixed native trace modes"):
            vk_all.probe(self.args, sparse + normal, {})

    def test_external_memory_diagnostics_are_isolated_and_complete(self):
        base = "dEQP-VK.api.external.memory.opaque_fd.dedicated.host_visible."
        self.assertTrue(isolated(base + "dup"))
        self.assertFalse(isolated(base + "export_multiple_times"))
        log = "File loading has finished (0 errors, 0 warnings)\nPVRCarbon|Finished"
        errors = ["PVRCarbon|ERROR: Failed to play vkGetMemoryFdKHR (Frame 0 Call 57): 'Unimplemented'",
                  "PVRCarbon|ERROR: Failed to playback call '57' (Unimplemented)"]
        for tag in ("pvrplay", "pvrself"):
            detail = tag + " exit 1 " + errors[0]
            check_play_diagnostic(tag, detail, errors, log)
            for msgs, output in ((errors + ["extra"], log), (errors[:1], log),
                                 (errors, log.replace("0 errors", "1 errors")), (errors, "")):
                with self.assertRaises(ValueError):
                    check_play_diagnostic(tag, detail, msgs, output)

    def test_opaque_fd_import_trace_exceptions_keep_export_controls(self):
        prefix = "dEQP-VK.api.external.memory.opaque_fd."
        for allocation in ("dedicated", "suballocated"):
            for kind in ("buffer", "image", "host_visible", "device_only"):
                base = prefix + allocation + "." + kind + "."
                if kind in ("buffer", "image"):
                    operations = ("bind_export_import_bind", "export_bind_import_bind", "export_import_bind_bind")
                else:
                    operations = ("dup", "dup2", "dup3", "import_twice", "import_multiple_times", "send_over_socket")
                imports = list(enumerate(base + op for op in operations))
                for control in ("maintenance5", "export_multiple_times", "dup22"):
                    batch = imports + [(99, base + control)]
                    self.assertEqual(vk_all.batch_length(batch), len(imports))
                    self.assertEqual(vk_all.batch_length(batch, cross=True), len(batch))
                for _, name in imports:
                    self.assertTrue(vk_all.needs_qpa_bounds(name))
                    self.assertFalse(vk_all.needs_qpa_bounds(name.replace("opaque_fd", "dma_buf")))

    def test_long_descriptor_pool_resets_leave_short_controls_traced(self):
        prefix = "dEQP-VK.api.descriptor_pool."
        cases = list(enumerate(prefix + suffix for suffix in (
            "out_of_pool_memory", "repeated_free_reset_long", "repeated_free_reset_short",
            "repeated_reset_long", "repeated_reset_short", "zero_pool_size_count",
        )))
        self.assertEqual([vk_all.needs_qpa_bounds(name) for _, name in cases],
                         [False, True, False, True, False, False])
        self.assertEqual([vk_all.batch_length(cases[i:]) for i in range(5)], [1, 1, 1, 1, 2])
        self.assertEqual(vk_all.batch_length(cases, cross=True), len(cases))
        self.assertFalse(vk_all.needs_qpa_bounds(prefix + "repeated_reset_long_other"))

    def test_max_size_sparse_uses_qpa_bounds_only_for_exact_native_case(self):
        prefix = "dEQP-VK.api.buffer.basic."
        cases = list(enumerate(prefix + suffix for suffix in (
            "max_size", "max_size_sparse", "size_max_uint64",
        )))
        self.assertEqual(vk_all.batch_length(cases), 1)
        self.assertEqual(vk_all.batch_length(cases[1:]), 1)
        self.assertEqual(vk_all.batch_length(cases, cross=True), 3)
        self.assertFalse(vk_all.needs_qpa_bounds(prefix + "max_size_sparse_other"))
        self.args.data = self.work
        self.args.deqp = self.work / "deqp-vk"
        self.args.timeout = 10

        def timed(cmd, work, env, timeout, names, *, qpa_limit, qpa_bounds):
            self.assertIsNotNone(qpa_bounds)
            qpa_bounds.windows.append(123456)
            return "", None

        name = cases[1][1]
        with patch.object(vk_all, "run_timed", timed), \
                patch.object(vk_all, "parse", return_value={name: ["Fail", "native failure"]}):
            result = vk_all.probe(self.args, cases[1:2], {})
        self.assertEqual(result["qpa_upper_ns"], [123456])
        self.assertEqual(result["rows"], [[1, name, "Fail", "native failure"]])

    def test_sparse_vertex_token_isolated_only_for_native_timing(self):
        prefix = "dEQP-VK.dgc.ext.graphics.misc."
        cases = list(enumerate(prefix + suffix for suffix in (
            "sequence_index_token", "sparse_vbo_token", "tg_push_constants_geom",
        )))
        self.assertEqual([vk_all.needs_qpa_bounds(n) for _, n in cases], [False, True, False])
        self.assertFalse(vk_all.needs_qpa_bounds(cases[1][1] + "_other"))
        self.assertEqual(vk_all.batch_length(cases), 1)
        self.assertEqual(vk_all.batch_length(cases[1:]), 1)
        self.assertEqual(vk_all.batch_length(cases, cross=True), 3)

    def test_sparse_buffer_create_keeps_non_sparse_control_traced(self):
        prefix = "dEQP-VK.api.buffer.suballocation.transfer_src.index.create."
        cases = list(enumerate(prefix + flags for flags in (
            "binding", "binding_aliased", "binding_residency",
            "binding_residency_aliased", "zero",
        )))
        self.assertEqual(vk_all.batch_length(cases), 4)
        self.assertEqual(vk_all.batch_length(cases[-1:] + cases), 1)
        self.assertEqual(vk_all.batch_length(cases, cross=True), 5)
        self.assertFalse(vk_all.needs_qpa_bounds(prefix + "zero"))
        self.assertFalse(vk_all.needs_qpa_bounds("dEQP-VK.other.create.binding"))

    def test_sparse_buffer_requirements_bound_only_the_sixteen_native_probes(self):
        prefix = "dEQP-VK.memory.requirements."
        for method in ("core", "create_info", "dedicated_allocation", "extended"):
            family = prefix + method + "."
            names = [family + "buffer.sparse" + suffix for suffix in (
                "", "_aliased", "_residency", "_residency_aliased",
            )]
            controls = [family + "buffer.regular", family + "image.sparse_tiling_optimal",
                        family + "image.sparse_residency_aliased_tiling_optimal",
                        names[-1] + "_other", prefix + "multiplane_image.sparse_optimal",
                        prefix + "other.buffer.sparse"]
            self.assertTrue(all(vk_all.needs_qpa_bounds(n) for n in names))
            self.assertFalse(any(vk_all.needs_qpa_bounds(n) for n in controls))
            self.assertTrue(all(vk_all.disposition(n) is None for n in names))
            cases = list(enumerate(controls[:1] + names + controls[1:]))
            self.assertEqual(vk_all.batch_length(cases), 1)
            self.assertEqual(vk_all.batch_length(cases[1:]), 4)
            self.assertEqual(vk_all.batch_length(cases, cross=True), len(cases))

    def test_sparse_memory_requirements_stay_separate_from_controls(self):
        prefix = "dEQP-VK.api.buffer_memory_requirements.create_"
        suffix = ".ext_mem_flags_excluded.method1.acc_struct_usage_bits"
        sparse = [(i, prefix + "sparse_binding" + flag + suffix)
                  for i, flag in enumerate(("", "_sparse_aliased", "_sparse_residency",
                                            "_sparse_residency_sparse_aliased"))]
        for flag in ("no_flags", "protected", "sparse_binding_unknown"):
            control = [(4, prefix + flag + suffix)]
            self.assertEqual(vk_all.batch_length(control + sparse), 1)
            self.assertEqual(vk_all.batch_length(sparse + control), 4)
            self.assertEqual(vk_all.batch_length(sparse + control, cross=True), 5)

    def test_batch_boundaries(self):
        cases = list(enumerate(self.names))
        self.assertEqual(vk_all.batch_length(cases), 9)
        self.assertEqual(vk_all.batch_length(cases[9:]), 4)
        self.assertEqual(vk_all.batch_length(cases[9:], cross=True), 2)
        shallow = [(i, n.replace("depth3", "depth2")) for i, n in cases[9:]] * 4
        self.assertEqual(vk_all.batch_length(shallow), 32)
        self.assertEqual(vk_all.batch_length(shallow, cross=True), 16)
        self.assertEqual(vk_all.batch_length(cases[:6]), 6)

    def test_multiple_descriptor_sets_get_individual_process_budgets(self):
        base = "dEQP-VK.binding_model.descriptor_buffer."
        for variant in ("sparse_binding_buffer", "sparse_residency_buffer", "traditional_buffer"):
            prefix = base + variant + "."
            slow = [(2, prefix + "multiple.graphics_ahit_buffers2_sets4")]
            before = [(0, prefix + "max.a"), (1, prefix + "max.b")]
            for cross in (True, False):
                self.assertEqual(vk_all.batch_length(before + slow, cross=cross), 2)
                self.assertEqual(vk_all.batch_length(slow + before, cross=cross), 1)

    @patch("builtins.print")
    def test_draw_timeout_preserves_prefix_and_resubmits_suffix(self, _):
        entered = []

        def probe(args, roster, env):
            rows = []
            for i, name in roster:
                entered.append(name)
                if name == self.names[10]:
                    rows.append([i, name, "SlowTimeout", "call 10, 5000000001 ns"])
                    return dict(rows=rows, seconds=6, cause="draw timeout")
                rows.append([i, name, "Pass", ""])
            return dict(rows=rows, seconds=12, cause="")

        with patch.object(vk_all, "probe", probe):
            vk_all.run(self.args, self.info)
            self.assertEqual(entered, self.names)
            self.args.retry_incomplete = True
            vk_all.run(self.args, self.info)
        self.assertEqual(entered, self.names)
        summary = json.loads((self.work / "progress.json").read_text())["all"]
        self.assertEqual(summary["completed"], len(self.names) - 1)
        self.assertEqual(summary["native"], {"Pass": len(self.names) - 1, "SlowTimeout": 1})
        self.assertEqual(summary["unentered"], 0)

    @patch("builtins.print")
    def test_single_retry_during_pause_then_resume(self, _):
        seen = []

        def probe(args, roster, env):
            rows = []
            for i, name in roster:
                seen.append(name)
                if len(seen) == 11:
                    rows.append([i, name, "Interrupted", "timeout"])
                    break
                rows.append([i, name, "Pass", ""])
            return dict(rows=rows, seconds=1, cause="")

        with patch.object(vk_all, "probe", probe):
            vk_all.run(self.args, self.info)
            self.assertEqual(seen, self.names[:11])
            self.args.retry_incomplete = True
            vk_all.run(self.args, self.info)
            summary = json.loads((self.work / "progress.json").read_text())
            self.assertEqual(summary["all"]["completed"], 11)
            self.assertEqual(seen, self.names[:11] + self.names[10:11])
            self.args.retry_incomplete = False
            (self.work / "pause").unlink()
            vk_all.run(self.args, self.info)
            self.assertEqual(seen, self.names[:11] + self.names[10:])
            summary = json.loads((self.work / "progress.json").read_text())
            self.assertEqual(summary["all"]["native"], {"Pass": len(self.names)})


class ImageCopyTests(unittest.TestCase):
    def test_only_core_use_after_copy_selects_page_guard(self):
        case = "dEQP-VK.api.copy_and_blit.core.use_after_copy.a8b8g8r8_srgb_pack32.general.32x32x1_regions"
        self.assertEqual(memory_tracking(case), "page_guard")
        self.assertEqual(memory_tracking(case.replace(".core.", ".copy_memory_indirect.")), "compare")
        self.assertEqual(memory_tracking(case.replace("use_after_copy", "resolve_image")), "compare")

    def test_mixed_tracking_keeps_standalone_checkpoint_order(self):
        names = ["dEQP-VK.api.copy_and_blit.core." + suffix for suffix in (
            "resolve_image.a", "use_after_copy.b", "use_after_copy.c", "resolve_image.d",
        )]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "api.gz").write_bytes(gzip.compress("\n".join(names).encode()))
            args = SimpleNamespace(out=root, index=root, batch=4, limit=0, cases=None,
                                   isolate=[], keep=False, retry=False)
            with patch("vk_groups.probe", side_effect=lambda a, p, ns: [
                dict(case=n, status="pass") for n in ns
            ]) as calls:
                family(args, "api")
                family(args, "api")
            self.assertEqual([c.args[2] for c in calls.call_args_list], [names[:1], names[1:3], names[3:]])
            rows = json.loads((root / "api/0.json").read_text())
            self.assertEqual([r["case"] for r in rows], names)

    def test_large_copy_gets_a_single_bounded_probe(self):
        base = "dEQP-VK.api.copy_and_blit.core.use_after_copy.a1r5g5b5_unorm_pack16."
        case = base + "transfer_dst_optimal.1024x1024x2_color_att_flag"
        small = base + "general.32x32x2_img2img"
        self.assertTrue(isolated(case))
        self.assertFalse(isolated(small))
        self.assertEqual(probe_allowance([case], 0), 1280 * MIB)
        self.assertEqual(probe_allowance([case], 300 * MIB), 1236 * MIB)
        self.assertEqual(probe_allowance([small], 0), 192 * MIB)
        self.assertEqual(probe_allowance([case, case], 0), 192 * MIB)

    def test_retry_prefix_keeps_prior_unrelated_failures(self):
        prefix = "dEQP-VK.api.copy_and_blit.core.resolve_image."
        done = {
            1: dict(case=prefix + "a", status="cross_error"),
            2: dict(case=prefix + "b", status="mismatch"),
            3: dict(case=prefix + "c", status="pass"),
            4: dict(case="dEQP-VK.api.command_buffers.other", status="cross_error"),
        }
        self.assertEqual(retry_indices(done, RETRYABLE, prefix), {1})
        self.assertEqual(retry_indices(done, {"mismatch"}, prefix), {2})
        self.assertEqual(retry_indices(done, RETRYABLE), {1, 4})

    def test_3d_x8_d24_uses_deterministic_host_memory(self):
        prefix = "dEQP-VK.api.copy_and_blit.copy_commands2.image_to_image."
        case = prefix + "all_formats.depth_stencil.3d_to_3d.x8_d24_unorm_pack32_x8_d24_unorm_pack32."
        for layout in ("general_general", "general_optimal", "optimal_general", "optimal_optimal"):
            self.assertTrue(isolated(case + layout))
            self.assertTrue(needs_initialization(case + layout))
        self.assertFalse(needs_initialization(case.replace("x8_d24_unorm_pack32", "d32_sfloat")))
        self.assertFalse(needs_initialization(case.replace(".image_to_image.", ".blit_image.")))
