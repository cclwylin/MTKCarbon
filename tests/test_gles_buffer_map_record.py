"""Recording standalone GLES3 read maps should never embed their output."""

import struct
import unittest

from gles_record import PTR, encode


def packet(op, fmt, *args):
    data = struct.pack("<I" + fmt, 0x02000000 | op, *args)
    return struct.pack("<II", 0x102, len(data)) + data


def events(target=0x8892, start=17, count=501, capacity=1019, *, usage=0x88E5, mapped=False):
    config = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8)
    data = (bytes(range(256)) * 4)[:capacity]
    padded = (len(data) + 3) & ~3
    upload = [
        packet(0xCF, "IQQIQQQ", target, 0, len(data), 2, 0, PTR, 0),
        packet(0x311, f"IQ{padded}sQI", target, len(data), data, 0, 1),
    ] if mapped else [
        packet(13, f"IQQQQ{padded}sQ", target, 0, len(data), PTR, len(data), data, 0),
    ]
    return [
        packet(3, "IIQ", target, 7, 0),
        packet(12, "IQQIQ", target, len(data), 0, usage, 0),
        *upload,
        config.ljust(268, b"\0") + struct.pack("<4I", 0x104, 160, 90, 3),
        packet(0xCF, "IQQIQQQ", target, start, count, 1, 0, PTR, 0),
        struct.pack("<II", 0x103, count),
        packet(0x311, "IQQI", target, 0, 0, 1),
    ]


def read_write_events(target=0x8892, partial=True):
    start, length = (17, 501) if partial else (0, 1019)
    padded = (length + 3) & ~3
    initial = (bytes(range(256)) * 4)[:1019]
    base = events(target, 0, len(initial))
    return [
        base[0],
        packet(12, "IQQQ1020sIQ", target, 1019, PTR, 1019, initial, 0x88E4, 0),
        *base[3:],
        packet(0xCF, f"IQQIQQQ{padded}s", target, start, length, 3, 0, PTR, length,
               initial[start:start + length]),
        packet(0x311, f"IQ{padded}sQI", target, length, b"z" * length, 0, 1),
        *base[4:],
    ]


class BufferMapRecordTests(unittest.TestCase):
    def test_read_write_preserves_preimage_and_update_between_two_full_reads(self):
        for target in (0x8892, 0x8893, 0x8F36, 0x8F37, 0x88EB, 0x88EC, 0x8C8E, 0x8A11):
            for partial in (True, False):
                mode = "map_read_write_partial" if partial else "map_read_write"
                parts = read_write_events(target, partial)
                calls, size, compute = encode(b"".join(parts), 2, buffer_read=True,
                                              buffer_upload=mode, buffer_usage=0x88E4)
                self.assertEqual((size, compute), (2038, False))
                self.assertIn(b"".join(parts[i][8:] for i in (0, 1, 3, 5, 6, 7, 8, 10)), calls)

    def test_read_write_needs_exact_order_ranges_contents_and_completed_maps(self):
        parts = read_write_events()

        def reject(seq, mode="map_read_write_partial", usage=0x88E4):
            with self.assertRaises(ValueError):
                encode(b"".join(seq), 2, buffer_read=True, buffer_upload=mode, buffer_usage=usage)

        reject(parts, mode="map_read_write")
        reject(parts, mode="map_write_partial")
        reject(parts, usage=0x88E5)
        reject(parts[:3] + parts[6:8] + parts[3:6] + parts[8:])
        reject(parts[:6] + parts[8:] + parts[6:8])
        for i, part in enumerate(parts):
            with self.subTest(i=i):
                reject(parts[:i] + parts[i + 1:])
                if i:
                    reject(parts[:i] + [part] + parts[i:])
        for i, bad in (
            (1, events(usage=0x88E4)[1]),
            (3, events()[4]),
            (4, struct.pack("<II", 0x103, 501)),
            (5, parts[7]),
            (6, packet(0xCF, "IQQIQQQ", 0x8892, 17, 501, 3, 0, PTR, 0)),
            (6, parts[6][:60] + b"X" + parts[6][61:]),
            (6, parts[6][:-1] + b"X"),
            (6, packet(3, "IIQ", 0x8892, 8, 0) + parts[6]),
            (6, read_write_events(0x8F36)[6]),
            (7, parts[5]),
            (7, parts[7][:-4] + bytes(4)),
            (8, events()[4]),
            (9, struct.pack("<II", 0x103, 501)),
            (10, parts[7]),
        ):
            with self.subTest(i=i):
                reject(parts[:i] + [bad] + parts[i + 1:])

    def test_static_draw_read_covers_the_entire_upload(self):
        parts = events(start=0, count=1019, usage=0x88E4, mapped=True)
        def record(parts):
            return encode(b"".join(parts), 1, buffer_read=True, buffer_usage=0x88E4,
                          buffer_upload="map_write")

        self.assertEqual(record(parts)[1:], (1019, False))
        with self.assertRaises(ValueError):
            record(events(usage=0x88E4, mapped=True))

    def test_partial_write_keeps_initial_data_and_only_the_modified_range(self):
        parts = events(start=0, count=1019, usage=0x88E4, mapped=True)
        initial = b"x" * 1019
        update = b"y" * 501
        parts[1] = packet(12, "IQQQ1020sIQ", 0x8892, 1019, PTR, 1019, initial, 0x88E4, 0)
        parts[2] = packet(0xCF, "IQQIQQQ", 0x8892, 17, 501, 2, 0, PTR, 0)
        parts[3] = packet(0x311, "IQ504sQI", 0x8892, 501, update, 0, 1)

        def record(parts):
            return encode(b"".join(parts), 1, buffer_read=True, buffer_usage=0x88E4,
                          buffer_upload="map_write_partial")

        calls, size, compute = record(parts)
        self.assertEqual((size, compute), (1019, False))
        self.assertIn(b"".join(parts[i][8:] for i in (1, 2, 3, 5, 7)), calls)
        self.assertNotIn(initial[:17] + update + initial[518:], calls)
        for i, bad in (
            (1, events(usage=0x88E4)[1]),
            (1, packet(12, "IQQQ1020sIQ", 0x8892, 1019, PTR, 1018, initial, 0x88E4, 0)),
            (1, parts[1][:-13] + b"Z" + parts[1][-12:]),
            (2, packet(0xCF, "IQQIQQQ", 0x8892, 16, 501, 2, 0, PTR, 0)),
            (3, events(mapped=True)[3]),
            (3, parts[3][:-13] + b"Z" + parts[3][-12:]),
            (5, events(mapped=True)[5]),
            (7, parts[3]),
        ):
            with self.subTest(i=i, bad=bad[:24]), self.assertRaises(ValueError):
                record(parts[:i] + [bad] + parts[i+1:])

    def test_write_map_serializes_one_complete_input_and_no_read_payload(self):
        for capacity in (12, 13, 14, 15, 1019):
            parts = events(0x88EB, 1, capacity - 1, capacity, mapped=True)
            log = b"".join(parts)
            with self.assertRaises(ValueError):
                encode(log, 1, buffer_read=True)
            calls, size, compute = encode(log, 1, buffer_read=True, buffer_upload="map_write")
            self.assertEqual((size, compute), (capacity - 1, False))
            self.assertIn(b"".join(parts[i][8:] for i in (2, 3, 5, 7)), calls)

    def test_write_map_rejects_missing_duplicate_or_inconsistent_operations(self):
        parts = events(mapped=True)
        def reject(i, replacement):
            log = b"".join(parts[:i] + [replacement] + parts[i + 1:])
            with self.subTest(i=i, packet=replacement[:48]), self.assertRaises(ValueError):
                encode(log, 1, buffer_read=True, buffer_upload="map_write")

        for i, part in enumerate(parts[1:], 1):
            reject(i, b"")
            reject(i, part + part)
        for start, count, flags in ((1, 1018, 2), (0, 1020, 2), (0, 1018, 2),
                                    (0, 1019, 1), (0, 1019, 3)):
            reject(2, packet(0xCF, "IQQIQQQ", 0x8892, start, count, flags, 0, PTR, 0))
        reject(2, events()[2])
        reject(2, packet(3, "IIQ", 0x8892, 8, 0) + parts[2])
        reject(3, packet(3, "IIQ", 0x8892, 8, 0) + parts[3])
        reject(3, events(0x8893, mapped=True)[3])
        reject(3, packet(0x311, "IQ1016sQI", 0x8892, 1019, b"", 0, 1))
        reject(3, packet(0x311, "IQ1020sQI", 0x8892, 1018, b"", 0, 1))
        reject(3, packet(0x311, "IQ1020sQI", 0x8892, 1019, b"", 1, 1))
        reject(3, parts[3][:-13] + b"X" + parts[3][-12:])
        reject(3, parts[3][:-4] + bytes(4))
        reject(3, parts[7])
        reject(7, parts[3])

    def test_buffer_usage_hints_must_match_the_requested_allocation(self):
        for base in (0x88E0, 0x88E4, 0x88E8):
            for usage in range(base, base + 3):
                log = b"".join(events(usage=usage))
                self.assertEqual(encode(log, 1, buffer_read=True, buffer_usage=usage)[1], 501)
                with self.assertRaises(ValueError):
                    encode(log, 1, buffer_read=True, buffer_usage=base + (usage + 1 - base) % 3)
            with self.assertRaises(ValueError):
                encode(b"".join(events(usage=base + 3)), 1, buffer_read=True, buffer_usage=base + 3)
        with self.assertRaises(ValueError):
            encode(b"".join(events(usage=0x88E0, mapped=True)), 1, buffer_read=True,
                   buffer_upload="map_write", buffer_usage=0x88E0)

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
