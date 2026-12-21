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

    def test_failed_flush_requires_matching_errors_and_never_commits_bytes(self):
        self.calls["glFlushMappedBufferRange"] = Mock()
        self.ctx.mapped = (0x8892, 0, 10, 0x12)
        for start, size in ((0, -1), (-1, 1), (9, 2), (0, 11), (18, 1)):
            stream = self.player.s = Stream.__new__(Stream)
            stream.pos = 0
            stream.data = struct.pack("<IqqQI", 0x8892, start, size, 1, 0x501)
            self.calls["glGetError"].return_value = 0x501
            self.player.failed_flush()
            self.calls["glFlushMappedBufferRange"].assert_called_with(0x8892, start, size)
        self.assertEqual(self.calls["glUnmapBuffer"].call_count, 5)
        stream.pos = 0
        stream.data = struct.pack("<IqqQI", 0x8892, 1, 1, 1, 0x501)
        with self.assertRaisesRegex(ValueError, "in-range"):
            self.player.failed_flush()
        self.calls["glBufferSubData"].assert_not_called()

    def mapped_error(self, start, size, access, expected, token=0, query=None, actual=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IqqIQIQIQI", 0x8892, start, size, access, 1, expected,
                             token, 0x0200003C, 0, expected if query is None else query)
        self.calls["glGetError"].return_value = expected if actual is None else actual
        self.player.buffers(0xCF)
        self.assertEqual(s.get(), 0x0200003C)

    def test_null_map_has_no_array_length(self):
        self.calls["glMapBufferRange"].return_value = None
        for start, size, access in ((-1, 1, 1), (1, -1, 1), (8, 3, 1), (0, 5, 0x1002)):
            self.mapped_error(start, size, access, 0x501)
        for access in (4, 5, 9, 0x11, 0x21):
            self.mapped_error(0, 5, access, 0x502)
        self.mapped_error(0, 0, 1, 0x502)
        self.assertIsNone(self.ctx.mapped)

    def test_preserve_outer_map_on_nested_error(self):
        self.ctx.mapped = (0x8892, 0, 5, 2)
        self.calls["glMapBufferRange"].side_effect = [1, None, 1, None]
        self.mapped_error(5, 4, 1, 0x502)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.mapped_error(5, 4, 1, 0x502, actual=0)
        self.assertEqual(self.calls["glUnmapBuffer"].call_count, 2)
        self.assertEqual(self.ctx.mapped, (0x8892, 0, 5, 2))

    def test_invalid_map_packets_rejected(self):
        with self.assertRaisesRegex(ValueError, "failed buffer map"):
            self.mapped_error(0, -1, 1, 0x501, token=1)
        with self.assertRaisesRegex(ValueError, "unexpected map failure"):
            self.mapped_error(0, 1, 1, 0x502)
        with self.assertRaisesRegex(ValueError, "unexpected map error"):
            self.mapped_error(0, -1, 1, 0x502)
        with self.assertRaisesRegex(ValueError, "inconsistent buffer probe error"):
            self.mapped_error(0, -1, 1, 0x501, query=0x502)
        self.calls["glMapBufferRange"].assert_not_called()
        self.calls["glMapBufferRange"].return_value = 1
        with self.assertRaisesRegex(ValueError, "returned success"):
            self.mapped_error(0, -1, 1, 0x501)

    def test_unmap_requires_false_and_invalid_operation(self):
        s = self.player.s = Stream.__new__(Stream)
        s.data = struct.pack("<IQQIIIQI", 0x8892, 0, 1, 0x502, 0, 0x0200003C, 0, 0x502)
        s.pos = 0
        self.calls["glGetError"].return_value = 0x502
        self.calls["glUnmapBuffer"].return_value = 0
        self.player.buffers(0x311)
        self.assertEqual(s.get(), 0x0200003C)
        s.pos = 0
        self.calls["glUnmapBuffer"].return_value = 1
        with self.assertRaisesRegex(ValueError, "returned success"):
            self.player.buffers(0x311)
        s.pos = 0
        s.data = struct.pack("<IQQII", 0x8892, 0, 1, 0x502, 1)
        with self.assertRaisesRegex(ValueError, "missing mapped buffer"):
            self.player.buffers(0x311)

    def test_invalid_allocation(self):
        for target, size, usage, error in (
            (0xFFFFFFFF, 0, 0x88E0, 0x500), (0x8892, 0, 0xFFFFFFFF, 0x500),
            (0x8892, -1, 0x88E0, 0x501), (0x8892, 0, 0x88E0, 0x502)
        ):
            if error == 0x502:
                self.ctx.bindings.clear()
            self.run_command(12, struct.pack("<IqQI", target, size, 0, usage), error)
            self.calls["glBufferData"].assert_called_with(target, size, None, usage)

    def test_allocation_debug_log_reproduces_recorder_query_only_for_two_errors(self):
        probe = self.calls["glGetBufferParameteriv"] = Mock()
        for target, error in ((0xFFFFFFFF, 0x500), (0x8892, 0x502)):
            self.ctx.bindings.clear()
            for count in (1, 2):
                probe.reset_mock()
                stream = self.player.s = Stream.__new__(Stream)
                stream.pos = 0
                stream.data = (struct.pack("<IqQIQIIQI", target, 0, 0, 0x88E0, 1, error,
                                           0x0200003C, 0, error)
                               + struct.pack("<IIQQQI", 0x0200003F, 0x9145, 12, 0, 1, count))
                self.calls["glGetError"].return_value = error
                self.player.buffers(12)
                self.assertEqual(stream.get(), 0x0200003C)
                self.assertEqual(probe.call_count, count - 1)
                if count == 2:
                    self.assertEqual(probe.call_args.args[:2], (target, 0x88BC))
                self.calls["glBufferData"].assert_called_with(target, 0, None, 0x88E0)
        stream.pos = 0
        self.calls["glGetError"].return_value = 0
        self.calls["glBufferData"].reset_mock()
        with self.assertRaisesRegex(ValueError, "buffer query error mismatch"):
            self.player.buffers(12)
        self.calls["glBufferData"].assert_not_called()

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


class CopyBufferTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.driver = {"glGetError": Mock(), "glCopyBufferSubData": Mock()}
        self.ctx = self.player.ctx = SimpleNamespace(
            bindings={0x8F36: 1, 0x8F37: 2}, buffer_sizes={1: 8, 2: 8},
            buffer_data={1: b"01234567", 2: bytes(8)}, index_bounds={2: {}}, mapped=None,
            check=Mock(), fn=lambda name, *_: self.driver[name],
        )

    def copy(self, start, offset, size, error=0, **kw):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IIqqqQ", 0x8F36, 0x8F37, start, offset, size, int(bool(error)))
        if error:
            s.data += struct.pack("<IIQI", error, 0x0200003C, 0, error)
        self.driver["glGetError"].return_value = error
        self.player.copy_buffer(**kw)

    def test_success_and_failed_copy_preserve_shadow(self):
        self.copy(1, 4, 4)
        self.assertEqual(self.ctx.buffer_data[2], bytes(4) + b"1234")
        self.assertNotIn(2, self.ctx.index_bounds)
        for args in ((-1, 0, 4), (0, -1, 4), (0, 0, -4), (0, 5, 4), (5, 0, 4)):
            self.copy(*args, 0x501)
        self.copy(0, 0, 4, 0x502, mapped=0x8F36)
        self.assertEqual(self.ctx.buffer_data[2], bytes(4) + b"1234")
        self.ctx.bindings[0x8F37] = 1
        self.copy(0, 1, 4, 0x501)
        self.assertEqual(self.ctx.buffer_data[1], b"01234567")
        self.copy(0, 4, 4)
        self.assertEqual(self.ctx.buffer_data[1], b"01230123")

    def test_wrong_copy_error_is_rejected_before_dispatch(self):
        with self.assertRaisesRegex(ValueError, "wrong copy error"):
            self.copy(0, -1, 4, 0x502)
        with self.assertRaisesRegex(ValueError, "unexpected copy failure"):
            self.copy(0, 0, 4, 0x501)
        self.driver["glCopyBufferSubData"].assert_not_called()
