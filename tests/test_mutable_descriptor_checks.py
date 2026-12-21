"""Only accept isolated, independently checked mutable descriptor playback failures."""

import hashlib
import struct
import unittest

from repair_status import current_verdict, descriptor_shader_stage
from vk_all_cross import isolated


PREFIX = "dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer.mutable_descriptor."
CASE = PREFIX + "compute_comp_type_mask1"
ERROR = " exit 1 PVRCarbon|ERROR: Failed to play vkGetDescriptorSetLayoutSizeEXT (Frame 0 Call {}): 'Unimplemented'"


def first_case():
    # CTS c9056165, sparse_binding_buffer index 5386. The shader checks
    # 59 values, independently of the number of set bits in the mask.
    digest = hashlib.sha256(struct.pack("<Q4I", 16, 59, 0, 0, 0)).hexdigest()
    shader = dict(stage="comp", checks=59,
                  source_sha256="7a58d9873e2c4b62d01b51ca3730739de3354d9166e71b2343831d3dd53f125e")
    return dict(case=CASE, status="cross_error", native="Pass", readbacks=1, native_sha256=digest,
                pvr_to_mtk=dict(match=True, capture_sha256=digest, replay_sha256=digest),
                mtk_to_pvr=dict(match=False, capture_sha256=digest, error="pvrplay" + ERROR.format(58)),
                mtk_self=dict(match=True, batch_size=1, replay_sha256=digest),
                vendor_self=dict(match=False, batch_size=1, error="pvrself" + ERROR.format(61)),
                descriptor_checks={k: shader.copy() for k in ("native", "pvr", "mtk")})


class MutableDescriptorChecks(unittest.TestCase):
    def test_readback_variants_are_isolated(self):
        for kind in ("sparse_binding", "sparse_residency", "traditional"):
            prefix = PREFIX.replace("sparse_binding", kind)
            for stage in ("compute_comp", "graphics_comp", "graphics_ahit", "graphics_call", "graphics_chit",
                          "graphics_miss", "graphics_rgen", "graphics_sect"):
                for mask in (1, 2, 3, 4, 6, 8, 12, 15, 16, 32, 48, 64, 128, 192, 240, 255):
                    name = f"{prefix}{stage}_type_mask{mask}"
                    self.assertEqual(descriptor_shader_stage(name), stage.split("_")[1])
                    self.assertTrue(isolated(name))

    def test_no_range_stages_and_unknown_masks_cannot_bypass_pause(self):
        names = [CASE + "_other", CASE.replace("sparse_binding", "custom"),
                 CASE.replace("compute_comp", "compute_ahit"), PREFIX + "graphics_frag_type_mask1024"]
        names += [CASE.replace("compute_comp", "graphics_" + stage)
                  for stage in ("frag", "geom", "tesc", "tese", "vert")]
        names += [CASE[:-1] + mask for mask in ("0", "01", "14", "256", "1028", "1279")]
        for name in names:
            with self.subTest(name=name):
                self.assertIsNone(descriptor_shader_stage(name))
                self.assertFalse(isolated(name))
                self.assertEqual(current_verdict(dict(first_case(), case=name)), "unresolved")

    def test_only_a_matching_shader_and_both_self_controls_explain_error(self):
        self.assertEqual(current_verdict(first_case()), "vendor_layout_play_unimplemented")
        for field in ("descriptor_checks", "mtk_self", "vendor_self", "pvr_to_mtk", "mtk_to_pvr"):
            row = first_case()
            del row[field]
            self.assertEqual(current_verdict(row), "unresolved")
        for tag in ("native", "pvr", "mtk"):
            row = first_case()
            row["descriptor_checks"][tag]["source_sha256"] = "0" * 64
            self.assertEqual(current_verdict(row), "unresolved")
        for changes in (dict(checks=1), dict(stage="ahit")):
            row = first_case()
            for shader in row["descriptor_checks"].values():
                shader.update(changes)
            self.assertEqual(current_verdict(row), "unresolved")
