"""Verify descriptor outputs even when the vendor cannot run its own capture."""

import gzip
import json
import unittest
from pathlib import Path

from repair_status import current_verdict, descriptor_shader_stage, fixed_descriptor_program
from vk_all_cross import isolated
from vk_groups import multiple_shader_checks


PREFIX = "dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer."
SOURCE = """
    uvec4 result = uvec4(0);
    for (uint i = 0; i &lt; 4096u;  i += 1365u) {
        if (condition) {
            result.x += 1;
        }
    }
    res_0_4.data[0] = result.x;
"""
SECTION = '<Section Name="{0}" Description="Program: {0}"><ShaderSource>{1}</ShaderSource></Section>'


class RobustDescriptorChecks(unittest.TestCase):
    def test_only_known_variants_select_an_ssbo_program(self):
        for case, program in (
            ("robust.buffer_access.compute_comp", "comp"),
            ("robust.null_descriptor.graphics_ahit_acceleration_structure", "ahit_as"),
            ("robust.null_descriptor_size.graphics_miss_uniform_texel_buffer", "miss"),
            ("single.graphics_sect_inline_uniform_block_commands_2", "sect"),
            ("single.compute_comp_acceleration_structure_commands_2", "comp_as"),
            ("single.compute_maintenance5", "comp"),
            ("single.non_buffer_aligned", "comp"),
            ("ycbcr_sampler.graphics_chit_array_3planes", "chit"),
        ):
            self.assertEqual(fixed_descriptor_program(PREFIX + case), program)
            self.assertEqual(descriptor_shader_stage(PREFIX + case), program.removesuffix("_as"))
            self.assertTrue(isolated(PREFIX + case))
        for case in (
            "robust.buffer_access.compute_comp_extra", "robust.buffer_access.graphics_vert",
            "robust.null_descriptor.graphics_frag_storage_buffer",
            "robust.null_descriptor_size.compute_comp_storage_texel_buffer",
            "robust.null_descriptor.compute_comp_inline_uniform_block",
            "single.compute_comp_input_attachment", "single.compute_comp_sampled_image_commands_3",
            "ycbcr_sampler.graphics_miss_3planes_array", "ycbcr_sampler.graphics_geom",
        ):
            self.assertIsNone(descriptor_shader_stage(PREFIX + case))
            self.assertFalse(isolated(PREFIX + case))

    def test_only_fixed_programs_allow_a_missing_unused_shader_marker(self):
        comp = SECTION.format("comp", SOURCE)
        alternate = SECTION.format("comp_as", SOURCE)
        marker = "<Text>Unused shaders: comp</Text>"
        self.assertEqual(multiple_shader_checks(comp, "comp", program="comp")["checks"], 4)
        self.assertEqual(multiple_shader_checks(comp + alternate + marker, "comp", program="comp_as")["checks"], 4)
        for text, program in (
            (comp, None), (comp + comp, "comp"), (comp + marker, "comp"),
            (comp + alternate, "comp"), (comp + alternate, "comp_as"), (alternate + marker, "comp_as"),
            (comp.replace("1365u", "0u"), "comp"), (comp.replace("4096u", "4000u"), "comp"),
            (comp.replace("+= 1;", "+= 2;"), "comp"),
        ):
            with self.assertRaises(ValueError):
                multiple_shader_checks(text, "comp", program=program)

    def test_recorded_controls_are_one_direction_only(self):
        path = Path(__file__).resolve().parents[1] / "reports/vk-descriptor-robust.json.gz"
        rows = json.loads(gzip.decompress(path.read_bytes()))["results"]
        self.assertEqual(len(rows), 36)
        for row in rows:
            self.assertEqual(current_verdict(row), "vendor_layout_play_unimplemented")
            self.assertEqual(row["status"], "cross_error")
            for key in ("vendor_self", "mtk_self", "descriptor_checks", "mtk_to_pvr", "pvr_to_mtk"):
                self.assertEqual(current_verdict({k: v for k, v in row.items() if k != key}), "unresolved")
            for change in ({"batch_size": 2}, {"match": True}, {"error": "unimplemented"}):
                altered = dict(row, vendor_self=dict(row["vendor_self"], **change))
                self.assertEqual(current_verdict(altered), "unresolved")
            for change in ({"checks": 0}, {"source_sha256": "a" * 64}):
                altered = dict(row["descriptor_checks"])
                altered["native"] = dict(altered["native"], **change)
                self.assertEqual(current_verdict(dict(row, descriptor_checks=altered)), "unresolved")
            stage = descriptor_shader_stage(row["case"])
            other = stage + "_as" if fixed_descriptor_program(row["case"]) == stage else stage
            checks = {k: dict(v, stage=other) for k, v in row["descriptor_checks"].items()}
            self.assertEqual(current_verdict(dict(row, descriptor_checks=checks)), "unresolved")
