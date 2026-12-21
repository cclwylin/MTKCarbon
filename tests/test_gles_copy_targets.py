"""Exercise ES 3.0 buffer copy targets, ranges and binding aliases."""

import itertools
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


TARGETS = (0x8892, 0x8893, 0x8F36, 0x8F37, 0x88EB, 0x88EC, 0x8C8E, 0x8A11)


class CopyTargetTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.player = Player.__new__(Player)
        self.ctx = self.player.ctx = SimpleNamespace(
            bindings={}, buffer_sizes={1: 8, 2: 8}, buffer_data={}, index_bounds={},
            mapped=None, check=Mock(), fn=lambda name, *_: getattr(self.driver, name),
        )

    def copy(self, src, dst, start, offset, size, error=0, mapped=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IIqqqQ", src, dst, start, offset, size, int(bool(error)))
        if error:
            s.data += struct.pack("<IIQI", error, 0x0200003C, 0, error)
        self.player.copy_buffer(mapped=mapped)

    def test_all_distinct_target_pairs_copy_only_the_requested_range(self):
        for src, dst in itertools.permutations(TARGETS, 2):
            with self.subTest(src=src, dst=dst):
                self.driver.reset_mock()
                self.ctx.bindings = {src: 1, dst: 2}
                self.ctx.buffer_data = {1: b"01234567", 2: b"abcdefgh"}
                self.ctx.index_bounds = {1: {}, 2: {}}
                self.copy(src, dst, 2, 3, 3)
                self.driver.glCopyBufferSubData.assert_called_once_with(src, dst, 2, 3, 3)
                self.assertEqual(self.ctx.buffer_data, {1: b"01234567", 2: b"abc234gh"})
                self.assertEqual(self.ctx.index_bounds, {1: {}})

    def test_same_buffer_aliases_allow_adjacent_ranges_and_reject_overlap(self):
        src, dst = 0x88EC, 0x8A11
        self.ctx.bindings = {src: 1, dst: 1}
        self.ctx.buffer_data = {1: b"01234567"}
        self.copy(src, dst, 0, 4, 4)
        self.assertEqual(self.ctx.buffer_data[1], b"01230123")
        self.driver.glGetError.return_value = 0x501
        self.copy(src, dst, 0, 3, 4, error=0x501)
        self.driver.glCopyBufferSubData.assert_called_with(src, dst, 0, 3, 4)
        self.assertEqual(self.ctx.buffer_data[1], b"01230123")
        self.copy(dst, dst, 0, 2, 2)
        self.assertEqual(self.ctx.buffer_data[1], b"01010123")

    def test_mapping_via_another_binding_is_checked_by_buffer_identity(self):
        src, dst, alias = 0x8893, 0x88EB, 0x8C8E
        self.ctx.buffer_data = {1: b"01234567", 2: b"abcdefgh"}
        for key in (1, 2):
            self.ctx.bindings = {src: 1, dst: 2, alias: key}
            self.driver.glGetError.return_value = 0x502
            self.copy(src, dst, 0, 0, 8, error=0x502, mapped=alias)
            self.driver.glCopyBufferSubData.assert_called_with(src, dst, 0, 0, 8)
            self.assertEqual(self.ctx.buffer_data[2], b"abcdefgh")
            self.driver.glGetError.return_value = 0
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                self.copy(src, dst, 0, 0, 8, error=0x502, mapped=alias)

    def test_invalid_targets_and_unreported_invalid_ranges_do_not_dispatch(self):
        src, dst = 0x8A11, 0x88EC
        self.ctx.bindings = {src: 1, dst: 2}
        for pair in ((0, dst), (src, 0xDEAD)):
            with self.assertRaisesRegex(ValueError, "invalid copy parameters"):
                self.copy(*pair, 0, 0, 8)
        for args in ((0, 2, 7), (2, 0, 7), (-1, 0, 2), (0, -1, 2), (0, 0, -1)):
            with self.assertRaisesRegex(ValueError, "wrong copy error"):
                self.copy(src, dst, *args)
        self.driver.glCopyBufferSubData.assert_not_called()
