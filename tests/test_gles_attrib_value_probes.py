"""Rejected vertex attribute setters at GL_MAX_VERTEX_ATTRIBS."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import PTR, attrib_value_probe_packet


def words(*values):
    return struct.pack("<" + "I" * len(values), *values)


class AttribValueProbes(unittest.TestCase):
    def player(self, packet, limit=16, live=0x501):
        p = Player.__new__(Player)
        p.current = 1
        p.s = Stream.__new__(Stream)
        p.s.pos, p.s.data = 0, packet
        self.driver = Mock()
        self.driver.glGetError.return_value = live
        p.ctx = SimpleNamespace(context=1, check=Mock(), binding=Mock(return_value=limit),
                                fn=lambda name, *_: getattr(self.driver, name))
        return p

    def test_scalar_and_vector_layouts_preserve_components(self):
        for op in (*range(0x84, 0x8C), *range(0xF0, 0xF4)):
            with self.subTest(op=op):
                if op < 0xF0:
                    n = 1 + (op - 0x84) // 2
                    payload = words(*([0x3F800000] * n))
                    name = f"glVertexAttrib{n}f"
                else:
                    payload = words(0, 1, 0xFFFFFFFF, 0x80000000)
                    name = "glVertexAttribI4i" if op < 0xF2 else "glVertexAttribI4ui"
                prefix = words(0x02000000 | op, 16)
                if op & 1:
                    name += "v"
                    prefix += words(PTR, 0)
                    if op >= 0xF0:
                        prefix += words(4, 0)
                log = words(0x117, op, 16, 16) + payload + words(0x10A, 0x501)
                packet, end = attrib_value_probe_packet(log, 0)
                self.assertEqual(end, len(log))
                self.assertEqual(packet, prefix + payload + words(1, 0, 0x501, 0x0200003C, 0, 0, 0x501))
                p = self.player(packet[4:])
                p.gl(op)
                self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x501))
                p.ctx.binding.assert_called_once_with(0x8869)
                getattr(self.driver, name).assert_called_once()
                self.driver.glGetError.assert_called_once_with()

    def test_unverified_recording_is_rejected(self):
        valid = words(0x117, 0x84, 16, 16, 0, 0x10A, 0x501)
        for log in (valid[:12], valid[:-1], valid[:-4] + words(0x500),
                    valid[:-8] + words(0x10B, 0x501), words(0x117, 0x8C) + valid[8:],
                    words(0x117, 0x84, 15, 16) + valid[16:]):
            with self.assertRaises(ValueError):
                attrib_value_probe_packet(log, 0)

    def test_rejection_needs_invalid_live_index_and_matching_error_query(self):
        for op, args in ((0x84, words(16, 0)), (0x85, words(16, PTR, 0, 0)),
                         (0xF1, words(16, PTR, 0, 4, 0, 0, 0, 0, 0))):
            good = args + words(1, 0, 0x501, 0x0200003C, 0, 0, 0x501)
            for packet, limit in ((good, 17), (good[:-16], 16), (good[:-4] + words(0x500), 16),
                                  (args + words(2, 0, 0x501) + good[-16:], 16)):
                p = self.player(packet, limit)
                with self.assertRaises(ValueError):
                    p.gl(op)
                self.assertFalse(self.driver.mock_calls)
            p = self.player(good, live=0)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                p.gl(op)
