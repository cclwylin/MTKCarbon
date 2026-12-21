"""The recorder must not use rejected draws as a source of client bytes or images."""

import struct
import unittest

from gles_record import PTR, encode, vertex_draw_probe_packet


def event(op, error, *, mode=0, count=1, kind=0, instances=1, base=0, first=0, lo=0, hi=1, fbo=0):
    return struct.pack("<IIIiIiiiIIIII", 0x119, op, mode, count, kind, instances, base, first,
                       lo, hi, fbo, 0x10A, error)


class NegativeDrawRecordTests(unittest.TestCase):
    def check_packet(self, raw, expected, error):
        packet, end = vertex_draw_probe_packet(bytes(8) + raw + bytes(4), 8)
        self.assertEqual(end, 8 + len(raw))
        self.assertEqual(packet, expected + struct.pack("<QQIIQI", 0, 1, error, 0x0200003C, 0, error))

    def test_unused_indices_have_the_correct_zero_padded_size(self):
        # The test supplies only one byte even when count is 11. The failed
        # draw has no client data in the event and cannot expose adjacent bytes.
        for op, base in ((0xA6, 0), (0x30A, 1)):
            raw = event(op, 0x501, count=11, kind=0x1401, instances=-1, base=base)
            expected = struct.pack("<IIIIQQ", 0x02000000 | op, 0, 11, 0x1401, PTR, 11)
            expected += bytes(12) + struct.pack("<i", -1)
            if base:
                expected += struct.pack("<i", base)
            self.check_packet(raw, expected, 0x501)
        self.check_packet(event(41, 0x501, count=-1, kind=0x1401),
                          struct.pack("<IIiIQQ", 0x02000029, 0, -1, 0x1401, PTR, 0), 0x501)

    def test_rejections_preserve_range_base_and_instance_arguments(self):
        self.check_packet(event(0xA7, 0x501, kind=0x1401, lo=1, hi=0),
                          struct.pack("<6IQQI", 0x020000A7, 0, 1, 0, 1, 0x1401, PTR, 1, 0), 0x501)
        self.check_packet(event(0x309, 0x502, mode=4, kind=0x1405, base=1),
                          struct.pack("<4IQQII", 0x02000309, 4, 1, 0x1405, PTR, 4, 0, 1), 0x502)
        self.check_packet(event(0xA4, 0x501, instances=-1),
                          struct.pack("<4Ii", 0x020000A4, 0, 0, 1, -1), 0x501)
        self.check_packet(event(40, 0x506, fbo=1), struct.pack("<4I", 0x02000028, 0, 0, 1), 0x506)

    def test_only_complete_known_rejections_with_consistent_state(self):
        raw = event(40, 0x500, mode=0xFFFFFFFF)
        for bad in (
            raw[:-1], raw[:-8] + bytes(4) + raw[-8:], raw[4:] + bytes(4),
            event(40, 0x506), event(40, 0, count=-1), event(40, 0x500, mode=0xFFFFFFFF, fbo=1),
            event(41, 0x501, kind=0x1406), event(41, 0x500, kind=0xFFFFFFFF, first=1),
            event(0xA6, 0x501, count=0x7FFFFFFF, instances=-1, kind=0x1401),
            event(0x309, 0x502, mode=4, kind=0x1405, base=0), event(0xFE, 0x501),
        ):
            with self.subTest(raw=bad), self.assertRaises(ValueError):
                vertex_draw_probe_packet(bad, 0)
        with self.assertRaisesRegex(ValueError, "unexpected GLES vertex probe"):
            encode(raw, 1)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(raw, 1, vertex_probe=True)
