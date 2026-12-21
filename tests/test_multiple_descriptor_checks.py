"""Check the active CTS shader independently of the captured result."""

import hashlib
import struct
import unittest

from repair_status import current_verdict, multiple_stage
from vk_all_cross import isolated
from vk_groups import multiple_shader_checks


NAME = "dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer.multiple.compute_comp_buffers1_sets1"
BODY = """
    uvec4 result = uvec4(0);
    for (uint i = 0; i &lt; 512u; i += 170u) {
        if (condition) {
            result.x += 1;
        } else if (result.y == 0) {
            result.y = 1u;
        }
    }
    if (condition) {
        result.x += 1;
    }
    res_0_10.data[0] = result.x;
"""
QPA = (
    '<Section Name="comp" Description="Program: comp"><ShaderSource>unused</ShaderSource></Section>'
    '<Section Name="comp_as" Description="Program: comp_as"><ShaderSource>' + BODY + '</ShaderSource></Section>'
    '<Text>Unused shaders: comp</Text>'
)


class MultipleDescriptorChecks(unittest.TestCase):
    def test_only_known_variants_are_supported(self):
        for suffix in ("1_sets1", "1_sets3", "1_sets3_imm_samplers", "2_sets4",
                       "2_sets4_imm_samplers", "3_sets1", "8_sets1"):
            name = NAME.replace("1_sets1", suffix)
            self.assertEqual(multiple_stage(name), "comp")
            self.assertEqual(multiple_stage(name.replace("compute_comp", "graphics_ahit")), "ahit")
            self.assertTrue(isolated(name))
        for name in (NAME + "_other", NAME.replace("1_sets1", "1_sets1_imm_samplers"),
                     NAME.replace("compute_comp", "compute_vert"), NAME.replace("multiple", "single")):
            self.assertIsNone(multiple_stage(name))
            self.assertFalse(isolated(name))

    def test_only_active_shader_and_loop_contribute(self):
        evidence = multiple_shader_checks(QPA, "comp")
        self.assertEqual(evidence, dict(stage="comp_as", checks=5,
                                        source_sha256=hashlib.sha256(BODY.encode()).hexdigest()))

    def test_missing_or_unrecognized_checks_cannot_confirm_result(self):
        for text in (QPA + QPA, QPA.replace("shaders: comp", "shaders: comp_as"),
                     QPA.replace("512u", "511u"), QPA.replace("170u", "0u"),
                     QPA.replace("result.x +=", "result.x -="), QPA.replace("data[0]", "data[1]"),
                     QPA.replace("uvec4(0)", "uvec4(1)"), QPA.replace("if (condition) {", "")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                multiple_shader_checks(text, "comp")

    def test_unequal_shader_or_readback_leaves_error_unresolved(self):
        digest = hashlib.sha256(struct.pack("<Q4I", 16, 5, 0, 0, 0)).hexdigest()
        failure = " exit 1 PVRCarbon|ERROR: Failed to play vkGetDescriptorSetLayoutSizeEXT (Frame 0 Call 54): 'Unimplemented'"
        row = dict(case=NAME, native="Pass", native_sha256=digest, readbacks=1, status="cross_error",
                   pvr_to_mtk=dict(match=True, capture_sha256=digest, replay_sha256=digest),
                   mtk_to_pvr=dict(match=False, capture_sha256=digest, error="pvrplay" + failure),
                   vendor_self=dict(batch_size=1, match=False, error="pvrself" + failure),
                   mtk_self=dict(batch_size=1, match=True, replay_sha256=digest))
        self.assertEqual(current_verdict(row), "unresolved")
        row["descriptor_checks"] = {k: multiple_shader_checks(QPA, "comp") for k in ("native", "pvr", "mtk")}
        self.assertEqual(current_verdict(row), "vendor_layout_play_unimplemented")
        for key in ("native", "pvr", "mtk"):
            item = row["descriptor_checks"][key]
            for patch in (dict(stage="frag_as"), dict(source_sha256="0"*64), dict(checks=6)):
                row["descriptor_checks"][key] = dict(item, **patch)
                self.assertEqual(current_verdict(row), "unresolved")
            row["descriptor_checks"][key] = item
        for item in row["descriptor_checks"].values():
            item["checks"] = 6
        self.assertEqual(current_verdict(row), "unresolved")
