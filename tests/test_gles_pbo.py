"""Color clear events in GLES3 readback-only tests must retain all four channels."""
import struct
import unittest

from gles_record import PTR, encode


def words(*items):
    return struct.pack("<" + "I" * len(items), *items)


def packet(data):
    return words(0x102, len(data)) + data


def clear(code, *, target=0x1800, pointer=PTR, count=4):
    return struct.pack("<IIIQQ4IQ", 0x02000000 | code, target, 0, pointer, count,
                       40, 100, 50, 100, 0)


class TypedClearTests(unittest.TestCase):
    def test_glclear_before_float_read_requires_a_valid_color_mask(self):
        config = words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        read = struct.pack("<7IQQQ", 0x0200005C, 0, 0, 128, 128, 0x1908, 0x1406, PTR, 0, 0)
        for mask in (0x4000, 0x4500, 0, 0x100, 0x400, 0x4001):
            with self.subTest(mask=mask):
                events = (words(0x101) + config + words(15, mask, 0x104, 128, 128, 3)
                          + packet(read) + words(0x103, 262144))
                if mask not in (0x4000, 0x4500):
                    with self.assertRaisesRegex(ValueError, "without a recorded"):
                        encode(events, 1)
                    continue
                encoded, size, compute = encode(events, 1)
                self.assertEqual((size, compute), (262144, False))
                self.assertIn(words(0x0200000F, mask, 0, 0) + read, encoded)

    def encode_clear(self, op):
        config = words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        events = words(0x101) + config + packet(op) + words(0x104, 160, 90, 3)
        fmt, kind = {0x97: (0x1908, 0x1406), 0x98: (0x8D99, 0x1404),
                     0x99: (0x8D99, 0x1405)}[op[0]]
        read = struct.pack("<7IQQQ", 0x0200005C, 0, 0, 160, 90, fmt, kind, PTR, 0, 0)
        return encode(events + packet(read) + words(0x103, 230400), 1)

    def test_clear_only_keeps_color_attachment(self):
        for code in (0x97, 0x98, 0x99):
            with self.subTest(code=code):
                raw = clear(code)
                encoded, size, compute = self.encode_clear(raw)
                self.assertEqual(size, 230400)
                self.assertFalse(compute)
                self.assertIn(raw, encoded)

    def test_partial_color_cannot_qualify_as_a_clear(self):
        for call in (clear(0x98, count=1), clear(0x98, pointer=0), clear(0x98)[:-4]):
            with self.assertRaisesRegex(ValueError, "color clear"):
                self.encode_clear(call)

    def test_failed_clear_does_not_qualify_as_color(self):
        invalid = bytearray(clear(0x98)[:-8] + struct.pack("<QI", 1, 0x501))
        struct.pack_into("<i", invalid, 8, -1)
        with self.assertRaisesRegex(ValueError, "without a recorded"):
            self.encode_clear(invalid)

    def test_stencil_does_not_qualify_as_color(self):
        scalar = struct.pack("<IIIQQIQ", 0x02000098, 0x1802, 0, PTR, 1, 7, 0)
        with self.assertRaisesRegex(ValueError, "without a recorded"):
            self.encode_clear(scalar)
