"""Only isolated descriptor layout failures with two verified MTK replays are one-way."""

from collections import Counter
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from deqp_report import verify_vk
from repair_status import current_family, current_verdict, descriptor_layout_outputs, embedded_outputs
from vk_all_cross import isolated
from vk_groups import check_play_diagnostic


NAME = ("dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer."
        "embedded_imm_samplers.compute_comp_buffers1_samplers16_commands_2")
REFERENCE = "eb27f3d354581ab8a5d624ed4e1d2c35c67e965041e160650b1ee51b2a091259"
MAX_CASE = "dEQP-VK.binding_model.descriptor_buffer.sparse_binding_buffer.max.compute_comp_sampler4_resource4"
MAX_REFERENCE = "88d0cc78ab04b5ee63de41a391db39598abff3c1a480dd7d4b364b4044f6459e"
ERROR = "PVRCarbon|ERROR: Failed to play vkGetDescriptorSetLayoutSizeEXT (Frame 0 Call {}): 'Unimplemented'"


def checkpoint():
    return dict(
        case=NAME, index=4878, native="Pass", readbacks=1, native_sha256=REFERENCE,
        status="cross_error",
        pvr_to_mtk=dict(match=True, capture_sha256=REFERENCE, replay_sha256=REFERENCE),
        mtk_to_pvr=dict(match=False, capture_sha256=REFERENCE, error="pvrplay exit 1 " + ERROR.format(69)),
        vendor_self=dict(batch_size=1, match=False, error="pvrself exit 1 " + ERROR.format(72)),
        mtk_self=dict(batch_size=1, match=True, replay_sha256=REFERENCE),
    )


class EmbeddedSamplerTests(unittest.TestCase):
    def test_max_layout_checks_only_known_sampler_resource_pairs(self):
        for kind in ("sparse_binding", "sparse_residency", "traditional"):
            for stage in ("compute_comp", "graphics_ahit", "graphics_vert"):
                base = MAX_CASE.replace("sparse_binding", kind).replace("compute_comp", stage)
                for sampler, resource, expected in ((1, 1, 1), (1, 7, 7), (7, 1, 7), (2, 2, 2), (4, 4, 4)):
                    name = base.replace("4_resource4", f"{sampler}_resource{resource}")
                    self.assertEqual(descriptor_layout_outputs(name), expected)
                    self.assertEqual(embedded_outputs(name), 0)
                    self.assertTrue(isolated(name))
        for name in (MAX_CASE + "_commands_2", MAX_CASE.replace(".max.", ".multiple."),
                     MAX_CASE.replace("compute_comp", "compute_frag"), MAX_CASE.replace("4_resource4", "4_resource2"),
                     MAX_CASE.replace("sparse_binding", "other"), MAX_CASE.replace("sampler4", "sampler04")):
            self.assertFalse(isolated(name))
            self.assertEqual(descriptor_layout_outputs(name), 0)

    def test_max_requires_maximum_not_product_and_all_self_controls(self):
        row = dict(checkpoint(), case=MAX_CASE, index=5170)
        # The embedded sampler checkpoint contains 16, but max(4, 4) must yield 4.
        self.assertEqual(current_verdict(row), "unresolved")
        row = json.loads(json.dumps(row).replace(REFERENCE, MAX_REFERENCE))
        self.assertEqual(current_verdict(row), "vendor_layout_play_unimplemented")
        for side in ("vendor_self", "mtk_self", "mtk_to_pvr", "pvr_to_mtk"):
            self.assertEqual(current_verdict(dict(row, **{side: {}})), "unresolved")
        for side in ("vendor_self", "mtk_to_pvr"):
            changed = dict(row[side], error=row[side]["error"].replace("vkGetDescriptorSetLayoutSizeEXT",
                                                                      "vkGetMemoryFdKHR"))
            self.assertEqual(current_verdict(dict(row, **{side: changed})), "unresolved")

    def test_selected_cases_are_isolated(self):
        for kind in ("sparse_binding", "sparse_residency", "traditional"):
            name = NAME.replace("sparse_binding", kind)
            self.assertTrue(isolated(name))
            self.assertEqual(embedded_outputs(name), 16)
            self.assertEqual(embedded_outputs(name.replace("1_samplers16_commands_2", "3_samplers3")), 9)
        for value in ("2_samplers16", "1_samplers3", "3_samplers2", "1_samplers0"):
            self.assertFalse(isolated(NAME.replace("1_samplers16", value)))
        for name in (NAME + "_other", NAME.replace("embedded_imm_samplers", "single"),
                     NAME.replace("compute_comp", "other"), NAME.replace("sparse_binding", "other")):
            self.assertFalse(isolated(name))
            self.assertEqual(current_verdict(dict(checkpoint(), case=name)), "unresolved")

    def test_preserve_errors_and_require_the_cts_result(self):
        self.assertEqual(current_verdict(checkpoint()), "vendor_layout_play_unimplemented")
        for changes in (dict(case=NAME.replace("samplers16", "samplers8")), dict(status="pass"),
                        dict(native="Fail"), dict(readbacks=2), dict(mtk_self={}), dict(vendor_self={})):
            self.assertEqual(current_verdict(dict(checkpoint(), **changes)), "unresolved")
        row = json.loads(json.dumps(checkpoint()).replace(REFERENCE, "0" * 64))
        self.assertEqual(current_verdict(row), "unresolved")

    def test_both_recordings_and_independent_self_controls_required(self):
        for tag, key, value in (
            ("pvr_to_mtk", "replay_sha256", "b" * 64), ("pvr_to_mtk", "capture_sha256", "b" * 64),
            ("mtk_to_pvr", "capture_sha256", "b" * 64), ("mtk_to_pvr", "replay_sha256", REFERENCE),
            ("vendor_self", "batch_size", 2), ("vendor_self", "match", True),
            ("mtk_self", "batch_size", 2), ("mtk_self", "match", False),
            ("mtk_self", "replay_sha256", "b" * 64),
        ):
            row = checkpoint()
            row[tag][key] = value
            self.assertEqual(current_verdict(row), "unresolved")
        for tag in ("mtk_to_pvr", "vendor_self"):
            for old, new in (("Call ", "Call 0"), ("exit 1", "exit 2"), ("Unimplemented", "invalid"),
                             ("vkGetDescriptorSetLayoutSizeEXT", "vkGetMemoryFdKHR")):
                row = checkpoint()
                row[tag]["error"] = row[tag]["error"].replace(old, new)
                self.assertEqual(current_verdict(row), "unresolved")

    def test_incomplete_diagnostic_is_rejected(self):
        log = "File loading has finished (0 errors, 0 warnings)\nPVRCarbon|Finished"
        lines = [ERROR.format(72), "PVRCarbon|ERROR: Failed to playback call '72' (Unimplemented)"]
        for tag in ("pvrplay", "pvrself"):
            detail = f"{tag} exit 1 {lines[0]}"
            check_play_diagnostic(tag, detail, lines, log)
            for errors, text in ((lines[:1], log), (lines + ["another diagnostic"], log),
                                 ([lines[0], lines[1].replace("72", "73")], log), (lines, "")):
                with self.assertRaises(ValueError):
                    check_play_diagnostic(tag, detail, errors, text)

    def test_reports_separate_layout_from_fd_and_from_matches(self):
        row = checkpoint()
        family = dict(status=dict(cross_error=1), checked=1)
        vk = dict(current="binding_model", status=family["status"], families=dict(binding_model=family),
                  directions={"pvr_to_mtk": {"pass": 1}, "mtk_to_pvr": {"error": 1}})
        with TemporaryDirectory() as temp:
            root = Path(temp)
            f = root / "batches/binding_model/00004836.json.gz"
            f.parent.mkdir(parents=True)
            for valid in (True, False):
                if not valid:
                    row.pop("mtk_self")
                f.write_bytes(gzip.compress(json.dumps({"rows": [row]}).encode()))
                self.assertEqual(current_family(root, family, "binding_model")["ready"], valid)
                outputs, issues = Counter(), []
                record, fd, layouts = verify_vk(root / "batches", vk, outputs, issues)
                self.assertFalse(record or fd or outputs)
                self.assertEqual(len(issues), int(not valid))
                self.assertEqual(len(layouts), int(valid))
                if valid:
                    self.assertEqual(layouts[0]["vendor_recording_call"], 72)
                    self.assertEqual(layouts[0]["mtk_recording_call"], 69)
