"""Successful explicit buffer flushes commit only their mapped subranges."""

import ctypes
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

from gles_play import Player, Stream


ARRAY = 0x8892
CHECK = struct.pack("<IQI", 0x0200003C, 0, 0)
BINDINGS = {ARRAY: 0x8894, 0x8893: 0x8895, 0x8F36: 0x8F36, 0x8F37: 0x8F37,
            0x88EB: 0x88ED, 0x88EC: 0x88EF, 0x8C8E: 0x8C8F, 0x8A11: 0x8A28}


def flush(start, data, target=ARRAY, *, key=3, extent=None, at=None, count=None, errors=0):
    size = len(data)
    write = struct.pack("<IIqQ", 0x02020001, key, start, size if extent is None else extent)
    api = struct.pack("<IIqqQ", 0x020000AB, target, start if at is None else at,
                      size if count is None else count, errors)
    return write + data + bytes(-size % 4) + api


def unmap(target=ARRAY, size=0, errors=0, result=1):
    return struct.pack("<IIQQI", 0x02000311, target, size, errors, result)


class ExplicitFlushTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.driver = Mock()
        self.initial = b"0123456789abcdef"
        self.live = ctypes.create_string_buffer(self.initial, len(self.initial))
        self.driver.glMapBufferRange.side_effect = (
            lambda target, offset, length, access: ctypes.addressof(self.live) + offset
        )
        self.driver.glUnmapBuffer.return_value = 1
        self.ctx = self.player.ctx = SimpleNamespace(
            bindings=dict.fromkeys(BINDINGS, 3), buffers={3: 81}, binding=Mock(return_value=81),
            buffer_data={3: self.initial}, buffer_sizes={3: len(self.initial)}, index_bounds={3: {}},
            mapped=None, check=Mock(), fn=lambda name, *_: getattr(self.driver, name),
        )
        self.player.ssbo = []

    def replay(self, ops, *, target=ARRAY, token=1, captured=b"", base=3):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = (struct.pack("<IqqIQQQ", target, base, 10, 0x12, 0, token, len(captured))
                  + captured + bytes(-len(captured) % 4) + ops + b"next")
        self.player.buffers(0xCF)

    def test_relative_flushes_preserve_unmodified_data_on_all_targets(self):
        for target, binding in BINDINGS.items():
            with self.subTest(target=target):
                self.driver.reset_mock()
                self.live.raw = self.ctx.buffer_data[3] = self.initial
                self.ctx.index_bounds[3] = {}
                self.replay(CHECK + flush(1, b"ABC", target) + CHECK + flush(8, b"XY", target)
                            + CHECK + unmap(target), target=target)
                self.ctx.binding.assert_called_with(binding)
                self.driver.glMapBufferRange.assert_called_once_with(target, 3, 10, 0x12)
                self.assertEqual(self.driver.glFlushMappedBufferRange.call_args_list,
                                 [call(target, 1, 3), call(target, 8, 2)])
                self.driver.glUnmapBuffer.assert_called_once_with(target)
                self.assertEqual(self.live.raw, b"0123ABC789aXYdef")
                self.assertEqual(self.ctx.buffer_data[3], self.live.raw)
                self.assertNotIn(3, self.ctx.index_bounds)
                self.assertEqual(self.player.ssbo, [])
                self.assertEqual(self.player.s.take(4), b"next")

    def test_matching_map_and_call_required_before_any_write(self):
        first = flush(0, b"ab")
        for bad in (flush(-1, b"z"), flush(9, b"xy"), flush(0, b""), flush(1, b"z", key=4),
                    flush(1, b"z", target=0x8893), flush(1, b"z", at=2), flush(1, b"z", count=2),
                    flush(1, b"z", extent=2**64-1), flush(1, b"z", errors=1),
                    flush(1, b"z")[:-5], CHECK[:-4] + struct.pack("<I", 0x502)):
            with self.assertRaises(ValueError):
                self.replay(first + bad + unmap())
        for end in (unmap(target=0x8893), unmap(size=1), unmap(errors=1), unmap(result=0), b""):
            with self.assertRaises(ValueError):
                self.replay(first + end)
        for opts in (dict(token=0), dict(captured=b"z"), dict(base=7)):
            with self.assertRaises(ValueError):
                self.replay(first + unmap(), **opts)
        self.ctx.binding.return_value = 82
        with self.assertRaises(ValueError):
            self.replay(first + unmap())
        self.driver.glMapBufferRange.assert_not_called()
        self.assertEqual(self.ctx.buffer_data[3], self.initial)

    def test_live_failure_does_not_publish_to_cache(self):
        for failed in ("flush", "unmap"):
            self.ctx.check.side_effect = ValueError if failed == "flush" else None
            self.driver.glUnmapBuffer.return_value = failed != "unmap"
            with self.assertRaises(ValueError):
                self.replay(flush(1, b"xyz") + unmap())
            self.assertEqual(self.ctx.buffer_data[3], self.initial)
            self.assertIn(3, self.ctx.index_bounds)
        self.assertEqual(self.driver.glUnmapBuffer.call_count, 2)

    def test_no_flush_leaves_normal_unmap_path_unchanged(self):
        self.replay(unmap())
        self.assertEqual(self.ctx.mapped, (ARRAY, 3, 10, 0x12))
        self.assertEqual(self.player.s.get(), 0x02000311)
        self.player.buffers(0x311)
        self.assertIsNone(self.ctx.mapped)
        self.assertEqual(self.ctx.buffer_data[3], self.initial)
        self.driver.glMapBufferRange.assert_not_called()
