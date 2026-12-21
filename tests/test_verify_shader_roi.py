"""Check Vulkan sidecar validation using synthetic ToTxt calls, without replay."""

import unittest
from unittest.mock import patch

import verify_snapshot_trim as verifier


class ShaderROI(unittest.TestCase):
    def test_mixed_commands_and_hidden_packets(self):
        calls = {
            1: "vkCmdDraw",  # restored command buffer in init
            2: "vkAcquireNextImageKHR",
            3: "vkCmdDispatchIndirect",
            5: "vkCmdPipelineBarrier",  # UID 4 is omitted by ToTxt
            6: "vkCmdDrawIndexedIndirectCountKHR",
            7: "vkQueuePresentKHR",
            8: "vkCmdDispatch",
        }
        frame = dict(first_uid=2, last_uid=7, recorded_draws=1, recorded_dispatches=1)
        shader = dict(first_uid=3, last_uid=6, first_record=calls[3], last_record=calls[6],
                      record_count=4, recorded_draws=1, recorded_dispatches=1)
        regions = dict(roi=frame, frame_roi=frame.copy(), shader_roi=shader)
        verifier.verify_shader_roi(regions, calls)
        for key in shader:
            bad = dict(shader, **{key: 0})
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                verifier.verify_shader_roi(dict(regions, shader_roi=bad), calls)
        with self.assertRaisesRegex(ValueError, "frame_roi"):
            verifier.verify_shader_roi(dict(regions, frame_roi=dict(frame, last_uid=6)), calls)
        with self.assertRaisesRegex(ValueError, "shader_roi"):
            verifier.verify_shader_roi(dict(regions, shader_roi=None), calls)

    def test_single_dispatch(self):
        frame = dict(first_uid=2, last_uid=4, recorded_draws=0, recorded_dispatches=1)
        name = "vkCmdDispatchBaseKHR"
        shader = dict(first_uid=3, last_uid=3, first_record=name, last_record=name,
                      record_count=1, recorded_draws=0, recorded_dispatches=1)
        verifier.verify_shader_roi(dict(roi=frame, frame_roi=frame, shader_roi=shader), {3: name})

    def test_no_work_and_legacy_sidecars(self):
        rows = [(1, 0, "vkCreateInstance"), (2, 0, "vkQueuePresentKHR"), (3, 1, "vkDestroyInstance")]
        regions = {"roi_submit_uids": []}
        for key, (uid, _, name) in zip(("init", "roi", "teardown"), rows):
            regions[key] = dict(first_uid=uid, last_uid=uid, first_record=name, last_record=name,
                                record_count=1, api_call_count=1, recorded_draws=0,
                                recorded_dispatches=0, submit_count=0,
                                first_submit_uid=None, last_submit_uid=None)
        with patch.object(verifier, "csv_calls", return_value=rows):
            self.assertEqual(verifier.verify_regions(regions, None), 3)
            with self.assertRaises(ValueError):  # current CLI must supply both fields
                verifier.verify_shader_roi(regions, {})
            explicit = dict(frame_roi=regions["roi"], shader_roi=None)
            self.assertEqual(verifier.verify_regions(dict(regions, **explicit), None), 3)
            for key, value in explicit.items():
                with self.subTest(only=key), self.assertRaises(ValueError):
                    verifier.verify_regions(dict(regions, **{key: value}), None)
            explicit["shader_roi"] = {}
            with self.assertRaises(ValueError):
                verifier.verify_regions(dict(regions, **explicit), None)
