"""Indexed draw ranges and empty draws between primitive restart markers."""
import ctypes
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream
from gles_record import encode


def words(*values):
    return struct.pack("<" + "I" * len(values), *values)


def blob(data):
    return struct.pack("<Q", len(data)) + data + bytes(-len(data) % 4)


def packet(op, kind=0x1401, count=0, indices=b"", bounds=(0, 209), table=bytes(8)):
    fields = words(5, *bounds) if op == 0xA7 else words(5)
    fields += struct.pack("<IIQ", count, kind, 0x10000) + blob(indices)
    if op == 0xA6:
        fields += words(1)
    return fields + table + bytes(8)


class RangeTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.ctx = self.player.ctx = SimpleNamespace(
            enabled=set(), arrays={}, bindings={}, divisors={}, restart=True, vao=0,
            fn=Mock(return_value=Mock()),
        )

    def read(self, op, data):
        with patch("gles_play._read", return_value=([data + words(0x0200003C)], {})):
            self.player.s = Stream("test")
        self.player.draw(op)
        self.assertEqual(self.player.s.get(), 0x0200003C)

    def test_range_honors_restart_for_all_index_widths(self):
        for kind, fmt in ((0x1401, "B"), (0x1403, "H"), (0x1405, "I")):
            with self.subTest(kind=kind):
                marker = (1 << (8 * struct.calcsize(fmt))) - 1
                raw = struct.pack("<5" + fmt, marker, 2, 3, 4, marker)
                data = packet(0xA7, kind, 5, raw, (2, 4))
                self.ctx.restart = True
                self.read(0xA7, data)
                self.ctx.fn.assert_called_with("glDrawRangeElements", "uuuiup")
                args = self.ctx.fn.return_value.call_args.args
                self.assertEqual(args[:5], (5, 2, 4, 5, kind))
                self.assertEqual(ctypes.string_at(args[-1], len(raw)), raw)
                self.ctx.restart = False
                with self.assertRaisesRegex(ValueError, "outside declared"):
                    self.read(0xA7, data)

    def test_invalid_ranges_are_never_submitted(self):
        for bounds in [(2, 1), (0, 2), (2, 4)]:
            with self.assertRaisesRegex(ValueError, "range"):
                self.read(0xA7, packet(0xA7, count=3, indices=bytes([1, 2, 3]), bounds=bounds))
        self.ctx.fn.assert_not_called()

    def test_empty_client_table_keeps_following_packet_aligned(self):
        self.ctx.enabled = {0}
        self.ctx.arrays[0] = (2, 0x1406, 0, 0, 0, 0)
        wrapped = (1 << 64) - 8
        for op, skip, length in [(0xA7, 0, 1680), (41, wrapped, 16), (0xA6, wrapped, 16)]:
            table = struct.pack("<QIQ", 1, 0, skip) + blob(bytes(length))
            self.read(op, packet(op, table=table))
        for index, skip, length in [(1, 0, 16), (0, 1, 16), (0, wrapped, 8), (0, 0, 19)]:
            table = struct.pack("<QIQ", 1, index, skip) + blob(bytes(length))
            with self.assertRaises(ValueError):
                self.read(41, packet(41, table=table))
        self.ctx.fn.assert_not_called()

    def test_recorder_accepts_range_draw_as_only_graphics_call(self):
        config = words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        draw = words(0x020000A7) + packet(0xA7, count=3, indices=bytes([1, 2, 3]))
        events = words(0x101) + config + words(0x102, len(draw)) + draw
        output, size, compute = encode(events + words(0x100, 160, 90, 3, 1), 1)
        self.assertIn(draw, output)
        self.assertEqual(size, 57600)
        self.assertFalse(compute)
