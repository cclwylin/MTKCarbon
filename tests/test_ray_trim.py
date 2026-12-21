"""Check ray-tracing ROI and two-plane evidence without a GPU."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import ray_trim
import trim_regions
import verify_snapshot_trim


class RayTrim(unittest.TestCase):
    calls = ["instance_manifest", "vkCreateInstance", "vkCreateDevice",
             "vkCmdBuildAccelerationStructuresKHR", "vkQueueSubmit", "mapped_write",
             "vkResetCommandPool", "vkCmdTraceRaysKHR", "vkCmdCopyBuffer", "vkCmdCopyBuffer",
             "vkQueueSubmit", "vkQueueWaitIdle", "vkDestroyInstance"]
    log = "MTKCarbon: replayed 11 records, 0 presents"

    def regions(self):
        return trim_regions.vulkan_index(self.calls, 6, "setup", self.log, offscreen_rt=True)

    def test_ray_launch_is_neither_draw_nor_dispatch(self):
        regions = self.regions()
        self.assertEqual(regions["roi"], regions["frame_roi"])
        self.assertEqual(regions["init"]["recorded_trace_rays"], 0)
        self.assertEqual(regions["init"]["last_uid"], 5)
        self.assertEqual(regions["frame_roi"]["last_uid"], 11)
        self.assertEqual(regions["roi_submit_uids"], [10])
        self.assertEqual(regions["shader_roi"], dict(
            first_uid=7, last_uid=7, record_count=1, first_record="vkCmdTraceRaysKHR",
            last_record="vkCmdTraceRaysKHR", recorded_draws=0, recorded_dispatches=0,
            recorded_trace_rays=1))
        rows = [(i, int(i > 11), n) for i, n in enumerate(self.calls) if n.startswith("vk")]
        with patch.object(verify_snapshot_trim, "csv_calls", return_value=rows):
            verify_snapshot_trim.verify_regions(regions, None, offscreen_rt=True)
            regions["shader_roi"]["recorded_trace_rays"] = 0
            with self.assertRaisesRegex(ValueError, "recorded_trace_rays"):
                verify_snapshot_trim.verify_regions(regions, None, offscreen_rt=True)

    def test_wrong_boundary_launch_and_replay_count(self):
        for replacement in ("vkQueueWaitIdle", "vkQueuePresentKHR", "vkCmdTraceRaysKHR"):
            bad = self.calls.copy()
            bad[8] = replacement
            with self.subTest(name=replacement), self.assertRaises(ValueError):
                trim_regions.vulkan_index(bad, 6, "setup", self.log, offscreen_rt=True)
        for start, log in ((8, self.log), (6, self.log.replace("11", "12"))):
            with self.assertRaises(ValueError):
                trim_regions.vulkan_index(self.calls, start, "setup", log, offscreen_rt=True)

    def test_mixed_shader_commands(self):
        work = [(30, "vkCmdDispatch"), (32, "vkCmdDrawIndexed"), (35, "vkCmdTraceRaysIndirectKHR")]
        s = trim_regions.roi_ranges({}, work)["shader_roi"]
        self.assertEqual((s["first_uid"], s["last_uid"], s["record_count"]), (30, 35, 6))
        self.assertEqual((s["recorded_draws"], s["recorded_dispatches"], s["recorded_trace_rays"]),
                         (1, 1, 1))

    @patch.object(ray_trim, "_SIZE", 32)
    def test_auxiliary_bits_on_both_planes_and_no_rgba8_label(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src, out = folder / "source.raw", folder / "trim.raw"
            src.write_bytes(bytes(32))
            out.write_bytes(bytes(31))
            with self.assertRaisesRegex(ValueError, "two complete"):
                ray_trim._verify(src, out)
            for pos, name in ((15, "Output"), (31, "Indirect")):
                out.write_bytes(bytes(pos) + b'X' + bytes(31 - pos))
                with self.assertRaisesRegex(ValueError, name):
                    ray_trim._verify(src, out)
            out.write_bytes(src.read_bytes())
            readback = ray_trim._verify(src, out)
            self.assertEqual(readback["sha256"], sha256(bytes(32)).hexdigest())
            self.assertEqual([p["offset"] for p in readback["planes"]], [0, 16])
            result = dict(source_frames=2, regions=self.regions(), readback=readback)
            info = dict(source=str(src), frame_range=[0, 0], draw_range=None, result=result)
            trim_regions.publish(out, folder / "result.pvrcbn", info)
            meta = json.loads((folder / "result.json").read_text())["output"]
            self.assertEqual(meta["readback"]["planes"], readback["planes"])
            self.assertNotIn("rgba8_sha256", meta)
