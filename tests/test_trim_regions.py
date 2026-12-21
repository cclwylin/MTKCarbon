"""Verify output UIDs, trigger conditions, and no-clobber behavior."""
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

import trim_regions


def packet(op):
    return f"MTK_PACKET {op:08x}"


LOAD = "[gfxrecon] INFO - Loading state for captured frame 31"
END = "[gfxrecon] INFO - Finished loading state for captured frame 31"
BOOT = [packet(op) for op in (0x4000000, 0x4020000, 0x4000002, 0x400000B)]
# Restored command buffer containing a draw, then actual work before acquisition.
SETUP = BOOT + [packet(0x400006B), packet(0x400005B)]
FRAME = [packet(op) for op in (0x4000012, 0x4020003, 0x400006E, 0x2400009C, 0x4000012, 0x400009D)]
CLOSE = [packet(0x400000C), packet(0x4000001)]
PLAY = "MTKCarbon: replayed 11 records, 1 presents"


class Regions(unittest.TestCase):
    def test_restoration_draws_and_hidden_uids(self):
        log = "\n".join([LOAD, *SETUP, END, *FRAME, *CLOSE])
        regions = trim_regions.vulkan(log, PLAY, 30)
        self.assertEqual(regions["init"]["last_uid"], 6)
        self.assertEqual(regions["init"]["recorded_draws"], 1)
        self.assertEqual(regions["roi"]["first_uid"], 7)
        self.assertEqual(regions["roi"]["last_uid"], 12)
        self.assertEqual(regions["roi"]["api_call_count"], 5)
        self.assertEqual(regions["roi"]["record_count"], 6)
        self.assertEqual(regions["roi"]["recorded_dispatches"], 1)
        self.assertEqual(regions["frame_roi"], regions["roi"])
        self.assertEqual(regions["shader_roi"], dict(
            first_uid=9, last_uid=9, first_record="vkCmdDispatch", last_record="vkCmdDispatch",
            record_count=1, recorded_draws=0, recorded_dispatches=1))
        self.assertEqual(regions["roi_submit_uids"], [7, 11])
        self.assertEqual(regions["teardown"]["first_uid"], 13)
        self.assertEqual(regions["teardown"]["last_uid"], 14)

    def test_first_frame_without_snapshot(self):
        regions = trim_regions.vulkan("\n".join(SETUP + FRAME + CLOSE), PLAY, 0)
        self.assertEqual(regions["init"]["last_record"], "vkCreateDevice")
        self.assertEqual(regions["roi"]["first_uid"], 5)
        self.assertEqual(regions["roi"]["recorded_draws"], 1)
        self.assertEqual(regions["shader_roi"]["first_uid"], 5)
        self.assertEqual(regions["shader_roi"]["last_uid"], 9)
        self.assertEqual(regions["shader_roi"]["record_count"], 5)

    def test_dispatch_before_draw_and_internal_uid(self):
        calls = ["instance_manifest", "vkCreateInstance", "vkCreateDevice", "vkCmdDraw",
                 "vkCmdPipelineBarrier", "vkCmdDispatchIndirect", "mapped_write",
                 "vkCmdDrawIndexedIndirect", "vkQueueSubmit", "vkQueuePresentKHR",
                 "vkDestroyInstance"]
        regions = trim_regions.vulkan_index(calls, 4, "after setup", PLAY.replace("11", "9"))
        self.assertEqual(regions["shader_roi"], dict(
            first_uid=5, last_uid=7, first_record="vkCmdDispatchIndirect",
            last_record="vkCmdDrawIndexedIndirect", record_count=3,
            recorded_draws=1, recorded_dispatches=1))

    def test_clear_and_present_only_have_no_shader_region(self):
        calls = ["instance_manifest", "vkCreateInstance", "vkCreateDevice", "vkCmdDraw",
                 "vkCmdClearColorImage", "vkQueueSubmit", "vkQueuePresentKHR", "vkDestroyInstance"]
        regions = trim_regions.vulkan_index(calls, 4, "after setup", PLAY.replace("11", "6"))
        self.assertEqual(regions["frame_roi"]["record_count"], 3)
        self.assertIsNone(regions["shader_roi"])

    def test_gles_draw_buffers_is_state_and_indirect_dispatch_can_end_the_range(self):
        calls = [(20, "glDrawBuffers"), (21, "glDrawArraysInstanced"),
                 (22, "glDrawRangeElements"), (23, "glMemoryBarrier"),
                 (24, "glDispatchComputeIndirect"), (25, "glDrawBuffers"),
                 (26, "eglSwapBuffers")]
        frame = dict(first_uid=20, last_uid=26, record_count=7)
        regions = trim_regions.roi_ranges(frame, calls)
        self.assertEqual(regions["shader_roi"], dict(
            first_uid=21, last_uid=24, first_record="glDrawArraysInstanced",
            last_record="glDispatchComputeIndirect", record_count=4,
            recorded_draws=2, recorded_dispatches=1))

    def test_missing_ambiguous_or_corrupt_markers(self):
        for begin, end in [([], []), ([LOAD], []), ([LOAD], [END, END]),
                           ([LOAD], [END.replace("31", "32")]), ([END], [LOAD])]:
            with self.subTest(begin=begin, end=end), self.assertRaises(ValueError):
                trim_regions.vulkan("\n".join(begin + SETUP + end + FRAME + CLOSE), PLAY, 30)
        with self.assertRaises(ValueError):
            trim_regions.vulkan("\n".join(SETUP + FRAME + CLOSE), PLAY.replace("11", "10"), 0)

    def test_publish_pair_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            dest = folder / "frame.pvrcbn"
            source = folder / "input.pvrcbn"
            source.write_bytes(b"original")
            meta = dest.with_suffix(".json")
            data = dict(source_frames=3, frame_sha256=["digest"], regions={"roi": {}})
            info = dict(source=str(source), frame_range=[2, 2], draw_range=None, result=data)

            def publish():
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    out = Path(tmp, "out.pvrcbn")
                    out.write_bytes(b"verified")
                    trim_regions.publish(out, dest, info)

            meta.write_text("previous")
            with self.assertRaises(FileExistsError):
                publish()
            self.assertFalse(dest.exists())
            self.assertEqual(meta.read_text(), "previous")
            meta.unlink()
            dest.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                publish()
            self.assertFalse(meta.exists())
            self.assertEqual(dest.read_bytes(), b"existing")
            dest.unlink()
            publish()
            report = json.loads(meta.read_text())
            self.assertEqual(report["output"]["sha256"], sha256(dest.read_bytes()).hexdigest())
            self.assertEqual(report["source"]["frame_index"], 2)
            self.assertEqual(report["regions"], data["regions"])
            self.assertEqual(info["sidecar"], str(meta))

    def test_no_output_metadata_without_regions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "out.pvrcbn")
            dest = Path(tmp, "multi.pvrcbn")
            path.write_bytes(b"example")
            trim_regions.publish(path, dest, {"result": {}})
            self.assertEqual(dest.read_bytes(), b"example")
            self.assertFalse(dest.with_suffix(".json").exists())
