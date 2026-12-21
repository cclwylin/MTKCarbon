"""Helios RT packet selection with a synthetic stream and no GPU."""

from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import capture_zip
import full_stream
import ray_stream as rt
from writer import metadata


def packet(name, size, words=None):
    data = bytearray(size)
    pack_into('<I', data, 0, rt.OPCODES[name])
    for offset, value in (words or {}).items():
        pack_into('<I', data, offset, value)
    return bytes(data)


def device():
    data = bytearray(packet('vkCreateDevice', 396, {
        20: 3, 24: 1, 32: 1000347000, 36: 1, 44: 1000150013, 48: 1, 56: 1000257000,
        68: 1, 80: 1, 100: 1, 200: 3, 212: 3,
    }))
    for pos, ext in zip((220, 264, 312), rt._EXTENSIONS):
        pack_into('<QQ', data, pos, 1, len(ext))
        data[pos + 16:pos + 16 + len(ext)] = ext
    return bytes(data)


def fixture(sample=0):
    # Only the packet fields used to bound and validate selection are populated.
    barrier = packet('vkCmdPipelineBarrier', 88, {24: 1, 36: 1})
    end = packet('vkEndCommandBuffer', 16)
    submit = packet('vkQueueSubmit', 116, {4: 3, 12: 1, 24: 1, 64: 1, 76: 1})
    idle = packet('vkDeviceWaitIdle', 16)
    begin = [packet('vkResetCommandPool', 28), packet('vkBeginCommandBuffer', 48)]
    build = {64: 8, 72: 1, 84: 1, 104: 2, 124: 42, 184: 1}
    instances = packet('MappedWrite', 92, {4: 42, 20: 64})
    sbt = packet('MappedWrite', 156, {4: 43, 20: 128})
    copies = [packet('vkCmdCopyBuffer', 72, {12: src, 20: 9, 28: 1, 40: 1,
                                            56: i * rt._PLANE_SIZE, 64: rt._PLANE_SIZE})
              for i, src in enumerate((11, 12))]
    setup = [
        device(), packet('vkGetDeviceQueue', 36, {28: 3}),
        packet('vkAllocateCommandBuffers', 76, {44: 1, 60: 1}),
        packet('vkCreateRayTracingPipelinesKHR', 484),
        packet('vkCreateBuffer', 100, {36: rt._PLANE_SIZE, 84: 11}),
        packet('vkCreateBuffer', 100, {36: rt._PLANE_SIZE, 84: 12}),
        packet('vkCreateBuffer', 100, {36: rt._PLANE_SIZE * 2, 84: 9}),
        packet('vkBindBufferMemory', 40, {12: 9, 20: 5}),
        packet('vkMapMemory', 60, {12: 5, 28: rt._PLANE_SIZE * 2, 52: 41}),
        packet('vkMapMemory', 60, {12: 6, 28: 64, 52: 42}),
        packet('vkMapMemory', 60, {12: 7, 28: 128, 52: 43}),
        packet('vkUpdateDescriptorSets', 604, {12: 6, 24: 6, 152: 1, 164: 7, 192: 11,
                                               520: 5, 532: 7, 560: 12}),
        # A wait opcode inside shader data must not become a frame delimiter.
        packet('vkCreateShaderModule', 92, {36: 4, 52: 1, 60: rt.OPCODES['vkQueueWaitIdle']}),
        packet(rt._BUILD, 200, build), barrier, end, instances, submit, idle,
    ]
    update = [
        packet('vkGetAccelerationStructureBuildSizesKHR', 208, {64: 1, 76: 1, 96: 2}), *begin,
        packet(rt._BUILD, 200, {**build, 52: 1, 56: 8}), barrier, end,
        instances[:-4] + b'next', submit, idle,
    ]

    def render(first):
        return [
            *begin, barrier, packet('vkCmdBindPipeline', 24), packet('vkCmdBindDescriptorSets', 68),
            packet('vkCmdPushConstants', 128, {20: 256, 28: 80, 40: 80, 112: 0 if first else sample}),
            packet(rt._TRACE, 152, {140: 1920, 144: 1080, 148: 1}), barrier, *copies, barrier, end,
            *([sbt] if first else []), submit, packet('vkQueueWaitIdle', 16, {4: 3}),
        ]
    return setup, render(True), update + render(False), [idle, packet('vkDestroyInstance', 20)]


class RayStream(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name, 'source.pvrcbn')
        self.dest = Path(folder.name, 'trim.pvrcbn')

    def write(self, data, waits=True):
        self.source.write_bytes(metadata(queue_wait_frames=waits) + pack('<I', len(data)) + data)

    def test_detection_checks_device_before_source_and_requires_wait_delimiter(self):
        self.dest.write_bytes(bytes(20) + bytes(396))
        self.assertFalse(rt.matches(self.source, (self.dest, None)))
        self.dest.write_bytes(bytes(20) + device())
        for waits in (True, False):
            self.write(device(), waits)
            self.assertEqual(rt.matches(self.source, (self.dest, None)), waits)

    def test_selected_update_keeps_initial_shader_table_and_no_prior_launch(self):
        setup, first, second, close = fixture()
        self.write(b''.join(setup + first + second + close))
        # The fixture starts directly at vkCreateDevice. Use stdlib ZIP compression.
        write = capture_zip.write
        with patch.object(rt, '_prefix', return_value=([], 0)), \
                patch.object(capture_zip, 'write', lambda p, parts: write(p, parts, 'deflate')):
            total, names, start, original = rt.Stream(self.source).write(1, self.dest)
        self.assertEqual((total, start, original), (2, 20, (34, 56)))
        self.assertEqual(names.count(rt._TRACE), 1)
        self.assertEqual(names.index(rt._WAIT), 42)
        self.assertEqual(names[start - 1], 'mapped_write')
        self.assertEqual(rt._header(self.source), rt._header(self.dest))
        code, _ = full_stream._read(self.dest)
        self.assertEqual(code, [b''.join(setup + [first[-3]] + second + close)])

    def test_reference_preserves_preceding_work_and_teardown(self):
        setup, first, second, close = fixture()
        self.write(b''.join(setup + first + second + second + close))
        self.dest.write_bytes(bytes(20))
        with patch.object(rt, '_prefix', return_value=([], 0)):
            stream = rt.Stream(self.source)
        calls, _ = stream.reference(1, (self.dest, None), self.dest.parent)
        self.assertEqual(calls.read_bytes(), bytes(20) + b''.join(setup + first + second + close))

    def test_ambiguous_staging_buffer(self):
        setup, first, second, close = fixture()
        setup.insert(3, packet('vkCreateBuffer', 100, {36: rt._PLANE_SIZE * 2, 84: 10}))
        self.write(b''.join(setup + first + second + close))
        with patch.object(rt, '_prefix', return_value=([], 0)), \
                self.assertRaisesRegex(ValueError, 'unique staging buffer'):
            rt.Stream(self.source)

    def test_refuse_accumulation_before_writing(self):
        self.write(b''.join(b for group in fixture(sample=1) for b in group))
        with patch.object(rt, '_prefix', return_value=([], 0)), \
                self.assertRaisesRegex(ValueError, 'accumulation'):
            rt.Stream(self.source).write(1, self.dest)
        self.assertFalse(self.dest.exists())

    def test_external_marker_requires_the_same_uid(self):
        external = pack('<IQQQ', rt.OPCODES['MappedWrite'], 123, 0, 2**64 - 1)
        self.assertEqual(rt._size(external, 0, 'mapped_write', True), len(external))
        with self.assertRaisesRegex(ValueError, 'external attachment'):
            rt._size(external, 0, 'mapped_write', False)
