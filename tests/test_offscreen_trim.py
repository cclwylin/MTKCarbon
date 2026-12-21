"""Synthetic offscreen frame selection with no Vulkan driver or external assets."""
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import aster_trim as aster
import capture_zip
import full_stream
import offscreen_trim as iv
import trim_regions
from reader import WHOLE, fields
from writer import metadata


def packet(name, size, words=None):
    data = bytearray(size)
    pack_into("<I", data, 0, iv.OPCODES[name])
    for pos, value in (words or {}).items():
        pack_into("<I", data, pos, value)
    return bytes(data)


def write(ptr, data):
    return pack("<IQQQ", 0x04020003, ptr, 0, len(data)) + data


def invitro(path, bad_sbt=False, wrong_queue=False, overflow=False):
    header = metadata(queue_wait_frames=True, process="trace-carbon")
    tid = fields(fields(header[16:])[6])[1]
    calls = [packet("vkCreateDevice", 396), packet("vkGetDeviceQueue", 36, {28: 8})]
    data = [full_stream._DATA_HEADER, tid]

    def geometry(offset, blob):
        data.extend([pack("<II", len(calls), len(blob)), blob])
        calls.append(pack("<IQQQ", 0x04020003, 1, offset, WHOLE))

    def submit(cmd):
        return packet("vkQueueSubmit", 116, {4: 8, 12: 1, 24: 1, 64: 1, 76: 1, 84: cmd})

    idle = packet("vkDeviceWaitIdle", 16)
    wait = packet("vkQueueWaitIdle", 16, {4: 9 if wrong_queue else 8})
    for shot in range(2):
        handles = b"".join(pack("<I28x", 2 + shot * 3 + k) for k in range(3))
        calls.append(packet("vkCreateCommandPool", 68))
        for ptr, size in enumerate((512, 64, 128, 256, iv._SIZE), 1):
            calls.append(packet("vkMapMemory", 60, {28: size, 52: ptr}))
        calls.append(packet("vkGetRayTracingShaderGroupHandlesKHR", 56, {24: 3, 28: 96, 48: 96}) + handles)
        for cmd in (10, 20, 30):
            calls.append(packet("vkBeginCommandBuffer", 48, {4: cmd}))
        calls.extend([packet("vkCmdTraceRaysKHR", 152, {140: 640, 144: 360, 148: 1}),
                      packet("vkCmdDraw", 28), packet("vkCmdDispatch", 24), packet("vkCmdDispatch", 24),
                      packet("vkCmdCopyImageToBuffer", 108, {96: 1920, 100: 1080, 104: 1}),
                      write(3, (bytes(96) if bad_sbt else handles) + bytes(32)), write(2, bytes(64)),
                      write(4, b"A" * 256)])
        geometry(0, bytes([shot]) * 512)
        calls.extend([submit(10), idle, submit(20), idle, submit(30), wait])
        geometry(510 if overflow else 12, b"NEXT")
        calls.extend([write(4, b"B" * 256), submit(10), idle, submit(20), idle, submit(30), wait,
                      packet("vkDestroyCommandPool", 28)])
    calls.extend([packet("vkDestroyDevice", 20), packet("vkDestroyInstance", 20)])
    payload = b"".join(calls)
    code = header + pack("<I", len(payload)) + payload
    capture_zip.write(path, [("0.calls.pvrcbn.part", len(code), [code]),
                             ("0.data.pvrcbn.part", sum(map(len, data)), data)], compression="deflate")


class InVitro(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name, "source.pvrcbn")
        self.dest = Path(tmp.name, "trim.pvrcbn")
        # The synthetic streams start directly at vkCreateDevice.
        self.enterContext(patch.object(iv, "_prefix", side_effect=lambda _: ([], 0)))

    def test_shot_reuse_rebases_sbt_and_restores_geometry(self):
        invitro(self.src)
        original = capture_zip.write
        with patch.object(capture_zip, "write", side_effect=lambda p, parts: original(p, parts, "deflate")):
            calls, roi, _ = iv.Stream(self.src).write(3, self.dest)
        output = iv.Stream(self.dest)
        self.assertEqual(len(output.stops), 1)
        self.assertEqual(output.names, calls)
        self.assertEqual(output.packet(roi)[28:], b"B" * 256)
        handles = b"".join(pack("<I28x", k) for k in range(2, 5))
        self.assertEqual(output.packet(roi - 3)[28:124], handles)
        self.assertEqual(output.packet(calls.index("vkGetRayTracingShaderGroupHandlesKHR"))[56:], handles)
        self.assertEqual(output.external[roi - 1][4:], bytes([1]) * 12 + b"NEXT" + bytes([1]) * 496)
        log = f"MTKCarbon: replayed {len(calls)} records, 0 presents"
        regions = trim_regions.vulkan_index(calls, roi, "setup", log, offscreen=True)
        self.assertEqual(regions["init"]["recorded_trace_rays"], 1)
        self.assertEqual(regions["frame_roi"]["record_count"], 7)
        self.assertEqual(regions["frame_roi"]["submit_count"], 3)
        with self.assertRaisesRegex(ValueError, "one ray launch"):
            trim_regions.vulkan_index(calls, roi, "setup", log, offscreen_rt=True)

    def test_bad_inputs_rejected_before_output(self):
        for key, msg in (("bad_sbt", "shader group table"), ("wrong_queue", "queue wait"),
                         ("overflow", "invalid host write")):
            with self.subTest(key):
                src = self.src.with_name(key + ".pvrcbn")
                invitro(src, **{key: True})
                with self.assertRaisesRegex(ValueError, msg):
                    iv.Stream(src).write(3, self.dest)
                self.assertFalse(self.dest.exists())

    def test_frame_out_of_bounds(self):
        invitro(self.src)
        with self.assertRaisesRegex(ValueError, "frame out of range"):
            iv.Stream(self.src).write(4, self.dest)


class Aster(unittest.TestCase):
    def test_external_mesh_keeps_original_mapping_and_gets_new_uid(self):
        header = metadata(queue_wait_frames=True, process="python")
        tid = fields(fields(header[16:])[6])[1]
        calls = [packet("vkCreateDevice", 652), packet("vkGetDeviceQueue", 36, {28: 8}),
                 packet("vkCreateCommandPool", 68), packet("vkMapMemory", 60, {12: 2, 52: 28})]
        for i in range(2):
            calls.extend([packet("vkResetDescriptorPool", 28), packet("vkCmdDraw", 28)])
            if not i:
                mesh = len(calls)
                calls.append(pack("<IQQQ", 0x04020003, 28, 0, WHOLE))
            calls.append(packet("vkQueueSubmit", 116))
            for name in (*aster._COPY, *aster._RETIRE):
                name = "BufferRequirements" if name == "buffer_requirements" else name
                size = aster.snl_data._FIXED.get(iv.OPCODES[name] ^ 0x04000000, 88)
                words = {
                    "vkCreateBuffer": {36: iv._SIZE, 84: 10},
                    "vkMapMemory": {12: 3, 52: 29},
                    "vkCmdPipelineBarrier": {24: 1},
                    "vkCmdCopyImageToBuffer": {24: 10, 96: 1920, 100: 1080, 104: 1},
                    "vkQueueWaitIdle": {4: 8},
                    "vkUnmapMemory": {12: 3},
                }.get(name)
                calls.append(packet(name, size, words))
        calls.append(packet("vkDestroyInstance", 20))
        data = full_stream._DATA_HEADER + tid + pack("<II", mesh, 4) + b"MESH"
        payload = b"".join(calls)
        code = header + pack("<I", len(payload)) + payload
        with TemporaryDirectory() as tmp, patch.object(aster, "_prefix", return_value=([], 0)):
            source, result = Path(tmp, "in.pvrcbn"), Path(tmp, "out.pvrcbn")
            capture_zip.write(source, [("0.calls.pvrcbn.part", len(code), [code]),
                                       ("0.data.pvrcbn.part", len(data), [data])], compression="deflate")
            stream = aster.Stream(source)
            original = capture_zip.write
            with patch.object(capture_zip, "write", side_effect=lambda p, parts: original(p, parts, "deflate")):
                names, roi, _, _ = stream.write(1, result)
            _, external = full_stream._read(result)
            self.assertEqual([names.index("mapped_write")], list(external))
            self.assertNotEqual(next(iter(external)), mesh)
            self.assertLess(next(iter(external)), roi)
            self.assertEqual(next(iter(external.values()))[4:], b"MESH")
            self.assertEqual(names.count("vkCmdDraw"), 1)

    def test_only_updates_in_current_map_lifetime_are_restored(self):
        stream = aster.Stream.__new__(aster.Stream)
        stream.device = 0
        stream.names = ["vkMapMemory", "mapped_write", "vkUnmapMemory", "vkMapMemory",
                        "mapped_write", "mapped_write"]
        mapping = packet("vkMapMemory", 60, {12: 1, 52: 2})
        stream.packet = [mapping, write(2, b"old!"), packet("vkUnmapMemory", 20, {12: 1}),
                         mapping, write(2, b"prev"), write(2, b"next")].__getitem__
        self.assertEqual(stream._live_writes(6), {5})

    def test_copy_destination_and_pipeline_hoisted_before_roi(self):
        stream = aster.Stream.__new__(aster.Stream)
        stream.device = 0
        setup = ["vkCreateDevice"]
        commands = ["vkResetDescriptorPool", "vkCreateGraphicsPipelines", "vkCmdDraw", "vkQueueSubmit"]
        slot = commands + list(aster._COPY) + list(aster._RETIRE)
        stream.names = setup + slot * 2 + ["vkDestroyDevice", "vkDestroyInstance"]
        stream.starts = [1, 1 + len(slot)]
        stream.packet = lambda _: packet("vkMapMemory", 60, {12: 1, 52: 2})
        stream.stops = [s + len(slot) - 5 for s in stream.starts]
        keep, roi, start, stop = stream.select(1)
        names = [stream.names[i] for i in keep]
        self.assertEqual(names.count("vkCmdDraw"), 1)
        self.assertEqual(names.count("vkQueueWaitIdle"), 1)
        self.assertEqual(names.count("vkCreateBuffer"), 1)
        self.assertEqual(names.count("vkFreeCommandBuffers"), 1)
        self.assertLess(names.index("vkCreateBuffer"), roi)
        self.assertEqual(keep[roi], start)
        self.assertEqual(names[keep.index(stop)], "vkQueueWaitIdle")
        self.assertNotIn("vkCreateGraphicsPipelines", names[roi:])
