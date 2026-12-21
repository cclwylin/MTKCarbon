"""Keep ES2 texture query results typed and distinct from image readbacks."""

import struct
import unittest

from gles_record import PTR, encode, texture_query_packet


class TextureQueryRecordTests(unittest.TestCase):
    @staticmethod
    def event(op=0x49, target=0xDE1, pname=0x2802, value=0x2901, marker=0x10A, error=0):
        kind = "f" if op == 0x48 else "I"
        return struct.pack("<4I" + kind + "II", 0x11B, op, target, pname, value, marker, error)

    def test_integer_and_float_queries_keep_one_exact_enum(self):
        for op, kind in ((0x48, "f"), (0x49, "I")):
            for target in (0xDE1, 0x8513):
                for pname, value in ((0x2800, 0x2600), (0x2801, 0x2703), (0x2802, 0x812F), (0x2803, 0x8370)):
                    with self.subTest(op=op, target=target, pname=pname):
                        event = self.event(op, target, pname, value)
                        packet, end = texture_query_packet(b"skip" + event, 4)
                        self.assertEqual(end, 4 + len(event))
                        self.assertEqual(packet, struct.pack(
                            "<IIIQQQ" + kind + "IQI", 0x02000000 | op, target, pname, PTR,
                            0, 1, value, 0x0200003C, 0, 0))

    def test_malformed_and_failed_queries_are_not_emitted(self):
        for event in (self.event()[:-1], self.event(op=0x4A), self.event(target=0),
                      self.event(pname=0x912F), self.event(pname=0x2800, value=0x2700),
                      self.event(0x48, value=0x2901 + .5), self.event(0x48, value=float("nan")),
                      self.event(marker=0x102), self.event(error=0x500)):
            with self.assertRaises(ValueError):
                texture_query_packet(event, 0)

    def test_query_requires_opt_in_and_does_not_create_a_frame(self):
        with self.assertRaisesRegex(ValueError, "unexpected GLES texture query"):
            encode(self.event(), 1)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(self.event(), 1, texture_query=True)
