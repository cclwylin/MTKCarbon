"""The last-only Helios stream must be a valid single command-buffer recording."""

from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import benchmark_stream
import ray_batch
import ray_stream as rt
from reader import u32, u64, unpack
from test_ray_stream import fixture, packet
from writer import metadata


def barrier(src, dst, writes, reads):
    return packet('vkCmdPipelineBarrier', 88, {12: src, 16: dst, 24: 1, 36: 1,
                                               44: 46, 56: writes, 60: reads})


def allocation(buf, memory, pointer, usage):
    return [
        packet('vkCreateBuffer', 100, {36: 64, 44: usage, 84: buf}),
        packet('BufferRequirements', 60, {12: buf}),
        packet('vkGetBufferMemoryRequirements', 48, {12: buf}),
        packet('vkAllocateMemory', 100, {84: memory}),
        packet('vkBindBufferMemory', 40, {12: buf, 20: memory}),
        packet('vkMapMemory', 60, {12: memory, 28: 64, 52: pointer}),
        packet('vkGetBufferDeviceAddress', 48, {32: buf, 40: pointer}),
    ]


def source_frames():
    setup, first, second, close = fixture()
    for group in (setup, first, second):
        for i, p in enumerate(group):
            name = rt._NAMES[u32(p, 0)]
            if name == 'vkBeginCommandBuffer':
                group[i] = packet(name, 48, {20: 42, 32: 1})
            elif name == 'vkQueueSubmit':
                group[i] = packet(name, 116, {4: 3, 12: 1, 24: 1, 32: 4, 64: 1, 76: 1})
    reset, begin = first[:2]
    _, _, end, _, submit, idle = setup[-6:]
    # Scratch handles and the host mapping are deliberately reused.
    upload = [
        *allocation(101, 102, 103, 0x20001), reset, begin,
        packet('vkCmdCopyBuffer', 72, {12: 101, 20: 11, 28: 1, 40: 1, 64: 64}),
        barrier(0x1000, 0x2200000, 0x1000, 0x200020), end,
        packet('MappedWrite', 92, {4: 103, 20: 64}), submit, idle,
        packet('vkUnmapMemory', 20, {12: 102}),
        packet('vkDestroyBuffer', 28, {12: 101}),
        packet('vkFreeMemory', 28, {12: 102}),
    ]
    setup.remove(packet('vkMapMemory', 60, {12: 6, 28: 64, 52: 42}))
    setup[2:2] = [packet('vkCreateCommandPool', 68)]
    setup[-6:-6] = upload * 4 + allocation(13, 6, 42, 0xA0000) + [reset, begin]
    setup[-5] = second[4] = barrier(0x2000000, 0x2200000, 0x400000, 0x600000)
    for records, offset in [(first, 0), (second, 9)]:
        records[offset+2] = barrier(0x201000, 0x200000, 0x40, 0x60)
        records[offset+7] = barrier(0x200000, 0x1000, 0x40, 0x800)
        records[offset+10] = barrier(0x1000, 0x4000, 0x1000, 0x2000)
    return setup, first, second, close


class LastRayTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.source = self.work / 'source.pvrcbn'
        prefix = patch.object(rt, '_prefix', side_effect=lambda _: ([], 0))
        prefix.start()
        self.addCleanup(prefix.stop)

    def stream(self, records):
        data = b''.join(records)
        self.source.write_bytes(metadata(queue_wait_frames=True) + pack('<I', len(data)) + data)
        return rt.Stream(self.source, allow_single=True)

    def replay(self, records, frames, updates):
        s = self.stream(records)
        output = list(ray_batch.packets(s))
        names = [rt._NAMES[u32(p, 0)] for p in output]
        controls = ['vkResetCommandPool', 'vkBeginCommandBuffer', 'vkEndCommandBuffer',
                    'vkQueueSubmit', 'vkQueueWaitIdle']
        self.assertEqual([n for n in names if n in controls], controls)
        for i, n in enumerate(names):
            if n.startswith('vkCmd'):
                self.assertLess(names.index('vkBeginCommandBuffer'), i)
                self.assertLess(i, names.index('vkEndCommandBuffer'))
        self.assertNotIn('vkDeviceWaitIdle', names)
        self.assertEqual(names.count(rt._TRACE), frames)
        self.assertEqual(names.count(rt._BUILD), 1 + updates)
        self.assertEqual(names.count('vkCmdCopyBuffer'), 6)
        self.assertEqual(names.count('vkCmdUpdateBuffer'), updates)
        for i, name in enumerate(names):
            if name == 'vkCmdUpdateBuffer':
                self.assertEqual(names[i-1:i+3], ['vkCmdPipelineBarrier', name,
                                               'vkCmdPipelineBarrier', rt._BUILD])
                self.assertEqual(unpack(output[i], 12, 'QQQ'), (13, 0, 64))
                self.assertEqual(output[i][-4:], b'next')
        self.assertEqual(names.count('mapped_write'), 6)  # four uploads, TLAS and SBT
        created = {u64(p, 84) for n, p in zip(names, output)
                   if n == 'vkCreateBuffer' and u32(p, 44) == 0x20001}
        self.assertEqual(len(created), 4)
        self.assertEqual({u64(p, 12) for n, p in zip(names, output) if n == 'vkDestroyBuffer'}, created)
        self.assertLess(names.index('vkQueueWaitIdle'), names.index('vkDestroyBuffer'))
        self.assertLess(names.index('vkQueueWaitIdle'), names.index('vkFreeMemory'))
        self.assertEqual(b''.join(records), s.code)

    def test_multiple_frames_execute_all_rays(self):
        setup, first, second, close = source_frames()
        self.replay(setup + first + second + second + close, 3, 2)

    def test_both_single_frame_layouts(self):
        setup, first, second, close = source_frames()
        self.replay(setup + first + close, 1, 0)
        self.replay(setup + [first[-3]] + second + close, 1, 1)

    def test_reject_changed_dependencies_submissions_and_pool(self):
        for offset, field, value in [(4, 60, 0), (11, 16, 0), (16, 56, 0), (19, 16, 1),
                                     (7, 104, 73), (1, 12, 28), (10, 4, 25), (2, 32, 4),
                                     (4, 48, 1), (5, 12, 1), (7, 36, 1), (8, 12, 5)]:
            with self.subTest(offset=offset, field=field):
                setup, first, second, close = source_frames()
                second[offset] = bytearray(second[offset])
                pack_into('<I', second[offset], field, value)
                with self.assertRaises(ValueError):
                    list(ray_batch.packets(self.stream(setup + first + second + close)))

    def test_reject_extra_host_write_or_wrong_count(self):
        setup, first, second, close = source_frames()
        s = self.stream(setup + [first[-3]] + first + second + close)
        with self.assertRaisesRegex(ValueError, 'host updates'):
            list(ray_batch.packets(s))
        with self.assertRaisesRegex(ValueError, 'frame count'):
            ray_batch.prepare_last_only(self.source, self.work, 3)
        self.assertFalse((self.work / 'last.calls').exists())

    def test_offscreen_wait_sampling_and_other_sizes_fail_closed(self):
        for options in (dict(ordinal=2), dict(skip_waits=1), dict(wait_stride=2), dict(size=4096)):
            params = dict(size=benchmark_stream.HELIOS_HD_BYTES, last_only=True)
            with self.assertRaisesRegex(ValueError, 'Helios HD'):
                benchmark_stream.play_buffer(self.source, **(params | options))
