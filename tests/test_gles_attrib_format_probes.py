"""Negative ES 3.1 vertex pointer and split format probes."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import PTR, attrib_format_probe_packet


class AttribFormatTests(unittest.TestCase):
    def prepare(self, op, args, error, *, live=None):
        event = struct.pack("<IIIiIIi6I", 0x118, op, *args, 16, 2047, 0x10A, error)
        packet, end = attrib_format_probe_packet(event, 0)
        self.assertEqual(end, len(event))
        self.assertEqual(packet[:4], struct.pack("<I", 0x02000000 | op))
        self.assertEqual(packet[-16:], struct.pack("<IQI", 0x0200003C, 0, error))
        p = Player.__new__(Player)
        p.s = Stream.__new__(Stream)
        p.s.pos, p.s.data = 4, packet
        p.current = 1
        self.driver = Mock()
        self.driver.glGetError.return_value = error if live is None else live
        self.limits = {0x8869: 16, 0x82D9: 2047, 0x8894: 0}
        p.ctx = SimpleNamespace(context=1, check=Mock(), binding=self.limits.__getitem__,
                                vao=args[-1], bindings={}, arrays={}, split_vaos=set(),
                                fn=lambda name, *_: getattr(self.driver, name))
        return p

    def test_signed_stride_packed_control_and_invalid_integer_type(self):
        p = self.prepare(0x8C, (0, 1, 0x1400, 1, -1, 0, 0), 0x501)
        p.gl(0x8C)
        self.driver.glVertexAttribPointer.assert_called_once_with(0, 1, 0x1400, 1, -1, None)
        self.assertFalse(p.ctx.arrays)
        for size, error in ((2, 0x502), (4, 0)):
            p = self.prepare(0x8C, (0, size, 0x8368, 1, 0, 0, 0), error)
            p.gl(0x8C)
            self.assertEqual(0 in p.ctx.arrays, not error)
            self.driver.glGetError.assert_called_once()
        p = self.prepare(0xF4, (0, 4, 0x8368, 0, 0, 0, 0), 0x500)
        p.gl(0xF4)
        self.driver.glVertexAttribIPointer.assert_called_once_with(0, 4, 0x8368, 0, None)

    def test_non_vbo_probe_uses_only_a_local_address(self):
        for op, offset in ((0x8C, 24), (0xF4, 20)):
            p = self.prepare(op, (0, 1, 0x1400, int(op == 0x8C), 0, 1, 1), 0x502)
            self.assertEqual(struct.unpack_from("<Q", p.s.data, offset)[0], PTR)
            p.gl(op)
            local = self.driver.mock_calls[0].args[-1]
            self.assertIsNotNone(local)
            self.assertNotIsInstance(local, int)
            self.assertFalse(p.ctx.arrays)

    def test_split_format_only_accepts_matching_arguments_query_and_live_error(self):
        for op, args, error in ((0x138, (1, 4, 0x1406, 0, 0, 0, 1), 0x500),
                                (0x137, (1, 4, 0x1406, 0, 2048, 0, 1), 0x501),
                                (0x137, (1, 4, 0x1406, 0, 0, 0, 0), 0x502)):
            p = self.prepare(op, args, error)
            p.gl(op)
            self.assertFalse(p.ctx.split_vaos)
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, error))
            p = self.prepare(op, args, error)
            p.s.data = p.s.data[:-4] + bytes(4)
            with self.assertRaises(ValueError):
                p.gl(op)
            self.assertFalse(self.driver.mock_calls)
            p = self.prepare(op, args, error, live=0)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                p.gl(op)

    def test_invalid_limits_and_unverified_events_are_rejected(self):
        p = self.prepare(0x8C, (16, 1, 0x1400, 1, 0, 0, 0), 0x501)
        self.limits[0x8869] = 32
        with self.assertRaises(ValueError):
            p.gl(0x8C)
        self.assertFalse(self.driver.mock_calls)
        raw = struct.pack("<13I", 0x118, 0x138, 1, 4, 0x1406, 0, 0, 0, 1, 16, 2047, 0x10A, 0x500)
        for bad in (raw[:-1], raw[:-8] + bytes(8), raw[:-4] + struct.pack("<I", 0x501)):
            with self.assertRaises(ValueError):
                attrib_format_probe_packet(bad, 0)
