"""Raster probes must preserve rejected arguments and the application's error."""

import struct
import unittest

from gles_record import encode, raster_probe_packet


def event(op, args, error):
    return struct.pack("<II", 0x114, op) + args + struct.pack("<II", 0x10A, error)


class RasterRecordTests(unittest.TestCase):
    def test_recorded_words_and_error_query_are_contiguous(self):
        for op, args, error in (
            (96, struct.pack("<4i", 0, 0, -1, 0), 0x501),
            (141, struct.pack("<4i", 0, 0, 1, -1), 0x501),
            (88, struct.pack("<f", -1), 0x501),
            (100, struct.pack("<IIiI", 0x404, 0xFFFFFFFF, -1, 0xFFFFFFFF), 0x500),
            (0x13D, struct.pack("<5I", 0, 0, 1, 0xFFFFFFFF, 0x301), 0x500),
            (0x13E, struct.pack("<3I", 8, 1, 1), 0x501),
        ):
            with self.subTest(op=op):
                raw = event(op, args, error)
                packet, end = raster_probe_packet(bytes(4) + raw + bytes(8), 4)
                expected = struct.pack("<I", 0x02000000 | op) + args
                expected += struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error)
                self.assertEqual(packet, expected)
                self.assertEqual(end, 4 + len(raw))

    def test_only_a_known_rejection_with_an_immediate_matching_error(self):
        raw = event(34, struct.pack("<I", 0xFFFFFFFF), 0x500)
        for bad in (
            raw[:7], raw[:-1], raw[:-8] + bytes(4) + raw[-8:],
            event(34, struct.pack("<I", 0xFFFFFFFF), 0),
            event(34, struct.pack("<I", 0xFFFFFFFF), 0x501),
            event(34, struct.pack("<I", 0x201), 0x500),
            event(99, struct.pack("<IiI", 0x200, -1, 0xFFFFFFFF), 0x500),
            event(96, struct.pack("<4i", -1, -1, 5, 5), 0x501),
            event(0xFFFF, bytes(4), 0x500),
        ):
            with self.subTest(raw=bad), self.assertRaises(ValueError):
                raster_probe_packet(bad, 0)
        with self.assertRaisesRegex(ValueError, "unexpected GLES raster probe"):
            encode(raw, 1)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(raw, 1, fragment_probe=True)
