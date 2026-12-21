"""Invalid buffer operations must reproduce the driver's error without writes."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class NegativeBuffers(unittest.TestCase):
    def setUp(self):
        self.calls = {name: Mock() for name in (
            "glGetError", "glBufferData", "glBufferSubData", "glMapBufferRange", "glUnmapBuffer",
            "glBindBufferBase", "glBindBufferRange",
        )}
        self.player = Player.__new__(Player)
        self.ctx = self.player.ctx = SimpleNamespace(
            bindings={0x8892: 1}, buffer_sizes={1: 10}, mapped=None, check=Mock(),
            buffers={1: 41}, feedback_slots={}, binding={
                0x8A2F: 90, 0x8C8B: 4, 0x92DC: 16, 0x90DD: 80, 0x8A34: 16, 0x90DF: 16,
            }.__getitem__,
            fn=lambda name, *_: self.calls[name],
        )

    def run_command(self, op, payload, expected, actual=None, query=None):
        self.calls["glGetError"].return_value = expected if actual is None else actual
        stream = self.player.s = Stream.__new__(Stream)
        stream.pos = 0
        stream.data = payload + struct.pack("<QIIQI", 1, expected, 0x0200003C, 0,
                                            expected if query is None else query)
        self.player.buffers(op)
        self.assertEqual(stream.get(), 0x0200003C)
        self.assertEqual(self.ctx.buffer_sizes, {1: 10})

    def test_invalid_allocation(self):
        for target, size, usage, error in (
            (0xFFFFFFFF, 0, 0x88E0, 0x500), (0x8892, 0, 0xFFFFFFFF, 0x500),
            (0x8892, -1, 0x88E0, 0x501), (0x8892, 0, 0x88E0, 0x502)
        ):
            if error == 0x502:
                self.ctx.bindings.clear()
            self.run_command(12, struct.pack("<IqQI", target, size, 0, usage), error)
            self.calls["glBufferData"].assert_called_with(target, size, None, usage)

    def test_invalid_subrange(self):
        for start, size in ((-1, 1), (1, -1), (1, 15), (8, 8)):
            self.run_command(13, struct.pack("<IqqQ", 0x8892, start, size, 0), 0x501)
            self.calls["glBufferSubData"].assert_called_with(0x8892, start, size, None)

    def test_require_matching_error_and_bad_parameters(self):
        bad = struct.pack("<IqqQ", 0x8892, -1, 1, 0)
        with self.assertRaisesRegex(ValueError, "unexpected buffer error"):
            self.run_command(13, struct.pack("<IqqQ", 0x8892, 1, 1, 0), 0x501)
        with self.assertRaisesRegex(ValueError, "inconsistent buffer error"):
            self.run_command(13, bad, 0x501, query=0x502)
        self.calls["glBufferSubData"].assert_not_called()
        with self.assertRaisesRegex(ValueError, "buffer error mismatch"):
            self.run_command(13, bad, 0x501, actual=0)

    def test_remap_is_released_even_on_mismatch(self):
        self.ctx.mapped = (0x8892, 0, 5, 1)
        payload = struct.pack("<IqqQ", 0x8892, 1, 1, 0)
        with self.assertRaisesRegex(ValueError, "buffer error mismatch"):
            self.run_command(13, payload, 0x502, actual=0)
        self.calls["glMapBufferRange"].assert_called_once_with(*self.ctx.mapped)
        self.calls["glUnmapBuffer"].assert_called_once_with(0x8892)

    def test_indexed_bind_failures_keep_bindings(self):
        for target, slot, error in ((0xFFFFFFFF, 0, 0x500), (0x8892, 0, 0x500),
                                    (0x8A11, 90, 0x501), (0x8C8E, 4, 0x501)):
            payload = struct.pack("<III", target, slot, 1)
            self.run_command(0x90, payload, error)
            self.calls["glBindBufferBase"].assert_called_with(target, slot, 41)
            self.run_command(0x91, payload + struct.pack("<qq", 0, 4), error)
            self.calls["glBindBufferRange"].assert_called_with(target, slot, 41, 0, 4)
        for target, offset, size in ((0x8A11, 0, -1), (0x8A11, 0, 0), (0x8A11, 17, 4),
                                     (0x8C8E, 4, 5), (0x92C0, 5, 4), (0x90D2, 17, 4)):
            payload = struct.pack("<IIIqq", target, 0, 1, offset, size)
            self.run_command(0x91, payload, 0x501)
            self.calls["glBindBufferRange"].assert_called_with(target, 0, 41, offset, size)
        self.assertEqual(self.ctx.bindings, {0x8892: 1})
        self.assertEqual(self.ctx.feedback_slots, {})

    def test_indexed_bind_rejects_bad_error_records(self):
        for slot, key, error in ((0, 1, 0x501), (4, 1, 0x500), (4, 2, 0x501)):
            with self.assertRaisesRegex(ValueError, "indexed buffer probe"):
                self.run_command(0x91, struct.pack("<IIIqq", 0x8C8E, slot, key, 0, 4), error)
        bad = struct.pack("<IIIqq", 0x8C8E, 0, 1, 4, 5)
        with self.assertRaisesRegex(ValueError, "inconsistent buffer probe error"):
            self.run_command(0x91, bad, 0x501, query=0x500)
        self.calls["glBindBufferRange"].assert_not_called()
        with self.assertRaisesRegex(ValueError, "glBindBufferRange error mismatch"):
            self.run_command(0x91, bad, 0x501, actual=0)

    def test_valid_range_updates_binding_and_preserves_next_packet(self):
        stream = self.player.s = Stream.__new__(Stream)
        stream.pos = 0
        stream.data = struct.pack("<IIIqqQI", 0x8A11, 0, 1, 0, 8, 0, 0x0200003C)
        self.player.buffers(0x91)
        self.calls["glBindBufferRange"].assert_called_once_with(0x8A11, 0, 41, 0, 8)
        self.assertEqual(self.ctx.bindings[0x8A11], 1)
        self.assertEqual(stream.get(), 0x0200003C)
