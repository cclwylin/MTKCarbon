"""Buffer-texture commands are inputs, never framebuffer readbacks."""

import struct
import unittest

from gles_record import PTR, encode


CONFIG = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(268, b"\0")
FRAME = struct.pack("<7I", 15, 0x4000, 0x100, 16, 8, 3, 1)


def packet(op, fmt, *args):
    data = struct.pack("<I" + fmt, 0x02000000 | op, *args)
    return struct.pack("<II", 0x102, len(data)) + data


class TextureBufferRecordTests(unittest.TestCase):
    def test_view_uses_the_named_buffer_after_unbind(self):
        parts = [
            packet(3, "IIQ", 0x8C2A, 9, 0),
            packet(12, "IQQIQ", 0x8C2A, 131072, 0, 0x88E4, 0),
            packet(3, "IIQ", 0x8C2A, 0, 0),
            packet(6, "IIQ", 0x8C2A, 2, 0),
            packet(0x21B, "IIIQ", 0x8C2A, 0x8229, 9, 0),
            packet(0x21C, "IIIqqQ", 0x8C2A, 0x8058, 9, 16, 65537, 0),
        ]
        calls, size, compute = encode(CONFIG + b"".join(parts) + FRAME, 1)
        self.assertIn(b"".join(part[8:] for part in parts), calls)
        self.assertEqual((size, compute), (512, False))

    def test_queries_keep_their_scalar_type_and_do_not_become_frames(self):
        for prop, value in ((0x8C2D, 1), (0x919D, 256), (0x919E, 512)):
            for op, fmt in ((0x10C, "f"), (0x10D, "i")):
                initial = packet(op, "IiIQQQ" + fmt, 0x0DE1, 0, prop, PTR, 0, 1, 0)
                query = packet(op, "IiIQQQ" + fmt, 0x8C2A, 0, prop, PTR, 0, 1, value)
                with self.assertRaisesRegex(ValueError, "observed 0"):
                    encode(CONFIG + initial + query, 1)
                self.assertIn(initial[8:] + query[8:], encode(CONFIG + initial + query + FRAME, 1)[0])

    def test_texture_level_queries_keep_mips_without_creating_readbacks(self):
        parts = [packet(0x10C, "IiIQQQf", 0xDE1, level, 0x9106, PTR, 0, 1, 0)
                 for level in (0, 0, 0, 3)]
        parts.append(packet(0x10D, "IiIQQQi", 0x8515, 1, 0x805C, PTR, 0, 1, 8))
        events = CONFIG + b"".join(parts)
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(events, 1)
        self.assertIn(b"".join(part[8:] for part in parts), encode(events + FRAME, 1)[0])

    def test_invalid_inputs_do_not_masquerade_as_attachments_or_queries(self):
        for part in (
            packet(0x21B, "IIIQ", 0xDE1, 0x8229, 9, 0),
            packet(0x21B, "IIIQ", 0x8C2A, 0x1908, 9, 0),
            packet(0x21B, "IIIQ", 0x8C2A, 0x8229, 0, 0),
            packet(0x21C, "IIIQ", 0x8C2A, 0x8229, 9, 0),
            packet(0x21C, "IIIqqQ", 0x8C2A, 0x8229, 9, -1, 64, 0),
            packet(0x21C, "IIIqqQ", 0x8C2A, 0x8229, 9, 0, 0, 0),
            packet(0x21C, "IIIqqQ", 0x8C2A, 0x8229, 9, 1 << 32, 64, 0),
            packet(0x10D, "IiIQQQ", 0x8C2A, 0, 0x919D, PTR, 0, 1),
            packet(0x10C, "IiIQQQf", 0x8C2A, 1, 0x919D, PTR, 0, 1, 512),
            packet(0x10D, "IiIQQQi", 0x8C2A, 0, 0x919E, PTR, 0, 2, 16),
            packet(0x10C, "IiIQQQf", 0xDE1, 3, 0x9106, 0, 0, 1, 0),
            packet(0x10C, "IiIQQQf", 0xDE1, 3, 0x9106, PTR, 1, 1, 0),
            packet(0x10C, "IiIQQQf", 0x9100, 1, 0x9106, PTR, 0, 1, 4),
        ):
            with self.subTest(part=part), self.assertRaisesRegex(ValueError, "texture buffer"):
                encode(CONFIG + part + FRAME, 1)
