"""A single pushed set never qualifies for the layout-size exception."""

import gzip
import json
import struct
import unittest
from pathlib import Path

from repair_status import current_verdict, descriptor_shader_stage, layout_control
from vk_all_cross import isolated
from vk_groups import template_loader_evidence


class PushDescriptorChecks(unittest.TestCase):
    def test_duplicate_template_token_requires_two_matching_vendor_logs(self):
        case = "dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer.push_template.compute_comp_sets2_push_set0_commands_2"
        token = 0x3010031
        packet = bytearray(76)
        struct.pack_into("<I", packet, 0, 0x040002B2)
        struct.pack_into("<I", packet, 20, 1000545006)
        struct.pack_into("<QQQ", packet, 52, token, token, 20)
        errors = [
            "PVRCarbon|ERROR: Failed to play vkGetDescriptorSetLayoutSizeEXT (Frame 0 Call 68): 'Unimplemented'",
            "PVRCarbon|ERROR: Failed to playback call '68' (Unimplemented)",
            "PVRCarbon|ERROR: File loading has finished (1 error, 0 warnings)",
            "PVRCarbon|ERROR: * Unrecognised call (Api: 3 Id: 49)",
        ]
        detail = "pvrself exit 1 " + errors[0]
        export = "\n".join(errors[2:])
        calls = ("#68 Frame 0 Thread 1 vkGetDescriptorSetLayoutSizeEXT\n"
                 "#720 Frame 0 Thread 1 vkCmdPushDescriptorSetWithTemplate2\n")
        evidence = template_loader_evidence(detail, errors, "PVRCarbon|Finished", packet, export, calls)
        control = dict(error=detail, match=False, batch_size=1, loader=evidence)
        self.assertTrue(layout_control(case, control))
        self.assertFalse(layout_control(case.replace("push_template", "push_descriptor"), control))
        self.assertFalse(layout_control(case.replace("_commands_2", ""), control))
        self.assertFalse(layout_control(case, dict(control, loader=dict(evidence, last_exported_call=68))))
        self.assertFalse(layout_control(case, dict(control, loader=dict(evidence, reason="other"))))
        for index in (0, 20, 24, 52, 60, 68):
            bad = bytearray(packet)
            bad[index] ^= 1
            with self.assertRaises(ValueError):
                template_loader_evidence(detail, errors, "PVRCarbon|Finished", bad, export, calls)
        for log, messages, text in ((export, errors + ["unexpected"], calls),
                                    (export.replace("49", "50"), errors, calls),
                                    (export, errors, calls + "#721 Frame 0 Thread 1 vkEndCommandBuffer"),
                                    (export, errors, calls.replace("#68", "#69"))):
            with self.assertRaises(ValueError):
                template_loader_evidence(detail, messages, "PVRCarbon|Finished", packet, log, text)

    def test_variants_and_set_numbers(self):
        for variant in ("push_descriptor", "push_template"):
            base = f"dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer.{variant}."
            for suffix in ("", "_commands_2"):
                for sets, slots in ((2, (0, 1)), (3, (0, 1, 2)), (4, (0, 3))):
                    for slot in slots:
                        name = base + f"compute_comp_sets{sets}_push_set{slot}{suffix}"
                        self.assertEqual(descriptor_shader_stage(name), "comp")
                        self.assertTrue(isolated(name))
                for bad in ("compute_comp_sets1_push_set0", "graphics_ahit_sets2_push_set2",
                            "graphics_comp_sets4_push_set1", "graphics_frag_sets3_push_set1",
                            "compute_comp_sets3_push_set0_single_buffer"):
                    self.assertIsNone(descriptor_shader_stage(base + bad + suffix))

    def test_independent_captures_and_required_evidence(self):
        path = Path(__file__).resolve().parents[1] / "reports/vk-push-descriptor.json.gz"
        rows = json.loads(gzip.decompress(path.read_bytes()))["results"]
        self.assertEqual(len(rows), 6)
        for row in rows:
            with self.subTest(case=row["case"]):
                if "_sets1_" in row["case"]:
                    self.assertEqual(current_verdict(row), "both")
                    continue
                self.assertEqual(current_verdict(row), "vendor_layout_play_unimplemented")
                for key in ("vendor_self", "mtk_self", "mtk_to_pvr", "pvr_to_mtk", "descriptor_checks"):
                    self.assertEqual(current_verdict({k: v for k, v in row.items() if k != key}), "unresolved")
                single = row["case"].split("_sets")[0] + "_sets1_push_set0"
                self.assertEqual(current_verdict(dict(row, case=single)), "unresolved")
