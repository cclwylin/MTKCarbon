"""Recording standalone GLES3 read maps should never embed their output."""

import struct
import unittest

from gles_record import PTR, encode


def packet(op, fmt, *args):
    data = struct.pack("<I" + fmt, 0x02000000 | op, *args)
    return struct.pack("<II", 0x102, len(data)) + data


def events(target=0x8892, start=17, count=501, capacity=1019):
    config = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8)
    data = (bytes(range(256)) * 4)[:capacity]
    padded = (len(data) + 3) & ~3
    return [
        packet(3, "IIQ", target, 7, 0),
        packet(12, "IQQIQ", target, len(data), 0, 0x88E5, 0),
        packet(13, f"IQQQQ{padded}sQ", target, 0, len(data), PTR, len(data), data, 0),
        config.ljust(268, b"\0") + struct.pack("<4I", 0x104, 160, 90, 3),
        packet(0xCF, "IQQIQQQ", target, start, count, 1, 0, PTR, 0),
        struct.pack("<II", 0x103, count),
        packet(0x311, "IQQI", target, 0, 0, 1),
    ]


class BufferMapRecordTests(unittest.TestCase):
    def test_buffer_read_is_opt_in_and_keeps_only_the_input_payload(self):
        for target in (0x8892, 0x8893, 0x8F36, 0x8F37, 0x88EB, 0x88EC, 0x8C8E, 0x8A11):
            for start, count in ((0, 1019), (17, 501)):
                with self.subTest(target=target, start=start):
                    parts = events(target, start, count)
                    log = b"".join(parts)
                    with self.assertRaisesRegex(ValueError, "without a recorded draw"):
                        encode(log, 1)
                    calls, size, compute = encode(log, 1, buffer_read=True)
                    self.assertEqual((size, compute), (count, False))
                    self.assertIn(parts[2][8:] + parts[4][8:] + parts[6][8:], calls)

    def test_range_follows_the_actual_allocation_and_padded_upload(self):
        for capacity in (12, 13, 14, 15):
            with self.subTest(capacity=capacity):
                log = b"".join(events(start=capacity - 7, count=7, capacity=capacity))
                self.assertEqual(encode(log, 1, buffer_read=True)[1:], (7, False))
                log = b"".join(events(start=capacity - 6, count=7, capacity=capacity))
                with self.assertRaisesRegex(ValueError, "unexpected buffer read map"):
                    encode(log, 1, buffer_read=True)

    def test_rejects_missing_or_duplicate_events(self):
        parts = events()
        for i, part in enumerate(parts):
            for replacement in (b"", part + part):
                if i == 0 and replacement:
                    continue  # Rebinding the same buffer is legal.
                with self.subTest(i=i, duplicate=bool(replacement)), self.assertRaises(ValueError):
                    encode(b"".join(parts[:i] + [replacement] + parts[i+1:]), 1, buffer_read=True)

    def test_rejects_mismatches_and_failed_calls(self):
        parts = events()
        for i, replacement in (
            (1, packet(12, "IQQIQ", 0x8892, (64 << 20) + 1, 0, 0x88E5, 0)),
            (1, packet(12, "IQQIQ", 0x8892, 1018, 0, 0x88E5, 0)),
            (2, packet(13, "IQQQQ1020sQ", 0x8892, 0, 1019, PTR, 1018, b"", 0)),
            (2, packet(13, "IQQQQ1020sQ", 0x8892, 0, 1019, PTR, 1019, b"", 1)),
            (4, events(0x8893)[4]),
            (4, events(start=520)[4]),
            (4, packet(0xCF, "IQQIQQQ", 0x8892, 17, 501, 2, 0, PTR, 0)),
            (4, packet(0xCF, "IQQIQQQ", 0x8892, 17, 501, 1, 0, 0, 0)),
            (4, packet(0xCF, "IQQIQQQ", 0x8892, 17, 501, 1, 0, PTR, 501)),
            (4, packet(3, "IIQ", 0x8892, 8, 0) + parts[4]),
            (5, struct.pack("<II", 0x103, 502)),
            (6, events(0x8893)[6]),
            (6, packet(0x311, "IQQI", 0x8892, 0, 0, 0)),
        ):
            with self.subTest(i=i, packet=replacement[:48]), self.assertRaises(ValueError):
                encode(b"".join(parts[:i] + [replacement] + parts[i+1:]), 1, buffer_read=True)
