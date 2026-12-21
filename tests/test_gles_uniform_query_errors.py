"""Rejected uniform getters have no result bytes, even with a non-null output."""
import ctypes as C
import struct
import unittest
from unittest.mock import Mock, patch

from gles_play import Context, Player, Stream, UNIFORM_QUERIES
from gles_record import PTR, uniform_query_packet


class UniformQueryErrors(unittest.TestCase):
    def packet(self, op, key, loc, size, error, *, name=None, marker=0x10A):
        fn, uniform = UNIFORM_QUERIES[op]
        event = struct.pack("<IIIiiIII", 0x11E, op, key, loc, size, 1, marker, error)
        data, end = uniform_query_packet(event, 0, name or "get_" + fn.lower(), {(1, 2): uniform})
        self.assertEqual(end, 32)
        self.assertEqual(data[:4], struct.pack("<I", 0x02000000 | op))
        return data[4:]

    def player(self, data, live=0x502):
        p = Player.__new__(Player)
        c = p.ctx = Context.__new__(Context)
        p.current = c.context = 1
        c.objects, c.bound_program = {1: 11, 4: 14, 5: 15}, 1
        c.uniform_names, c.uniform_locations = {(1, 2): b"fUnif_ivec4"}, {(1, 2): 7}
        c.check = Mock()
        calls = Mock()
        c.fn = lambda name, *_: (lambda: live) if name == "glGetError" else calls
        with patch("gles_play._read", return_value=([data], {})):
            p.s = Stream("in-memory")
        return p, calls

    def test_explicit_error_then_application_check(self):
        for op in UNIFORM_QUERIES:
            robust = op >= 0x24A
            for key, loc, error in ((0xFFFFFFFF, 2, 0x501), (4, 2, 0x502), (5, 2, 0x502), (1, -1, 0x502)):
                data = self.packet(op, key, loc, 90 if robust else 0, error)
                args = struct.pack("<Ii", key, loc) + (struct.pack("<i", 90) if robust else b"")
                self.assertEqual(data, args + struct.pack("<QQIIQI", PTR, 1, error, 0x0200003C, 0, error))

    def test_robust_remaps_objects_and_preserves_negative_size(self):
        for key, size in ((1, -1), (1, 0), (4, 90), (5, 90)):
            p, calls = self.player(self.packet(0x24C, key, 2, size, 0x502))
            p.gl(0x24C)
            self.assertEqual(calls.call_args.args[:3], (key + 10, 7, size))
            self.assertGreaterEqual(C.sizeof(calls.call_args.args[-1]), max(64, size))
            self.assertEqual(p.s.take(16), struct.pack("<IQI", 0x0200003C, 0, 0x502))

    def test_wrong_arguments_or_error(self):
        for key, loc, size, error in ((1, 2, 90, 0x502), (4, 3, 90, 0x502), (5, 2, -1, 0x502),
                                      (4, 2, 90, 0x501), (4, -1, 90, 0x502), (1, 2, 0, 0)):
            with self.assertRaises(ValueError):
                self.packet(0x24B, key, loc, size, error)
        for kwargs in (dict(name="get_uniformfv"), dict(marker=0)):
            with self.assertRaises(ValueError):
                self.packet(0x4C, 4, 2, 0, 0x502, **kwargs)

    def test_incomplete_or_inconsistent_error_pair(self):
        data = self.packet(0x4C, 4, 2, 0, 0x502)
        for bad in (data[:-1], data[:-4] + bytes(4), data[:8] + bytes(8) + data[16:]):
            p, calls = self.player(bad)
            with self.assertRaises(ValueError):
                p.gl(0x4C)
            calls.assert_not_called()
        p, calls = self.player(data, live=0)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            p.gl(0x4C)
        calls.assert_called_once()
