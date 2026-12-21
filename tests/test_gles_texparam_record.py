"""Negative texture parameter probes preserve the application's glGetError."""
import struct
import unittest

from gles_coverage import cross_environment
from gles_record import PTR, encode


def probe(op, target, pname, bits, error, marker=0x10A):
    return struct.pack("<7I", 0x10F, op, target, pname, bits, marker, error)


class TextureParameterCapture(unittest.TestCase):
    def test_only_negative_texture_parameters_opt_in(self):
        base = "dEQP-GLES31.functional.debug.negative_coverage."
        key = "MTK_GLES_TEXPARAM_PROBE"
        for leaf in ("callbacks.texture.texparameteri", "log.texture.texparameterIiv",
                     "get_error.texture.srgb_decode_texparameterIuiv"):
            self.assertEqual(cross_environment(base + leaf)[key], "1")
        for leaf in ("callbacks.texture.texparameteri_extra", "log.texture.teximage3d",
                     "get_error.texture.samplerparameterf"):
            self.assertNotIn(key, cross_environment(base + leaf))

    def test_scalar_vector_and_padded_border_followed_by_query(self):
        config = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8)
        clear_frame = struct.pack("<7I", 15, 0x4000, 0x100, 16, 16, 3, 1)
        for op, target, pname, bits, error in (
            (106, 0xDE1, 0x8A48, 0xBF800000, 0x500),  # -1.0f
            (108, 0xDE1, 0x813D, 0xFFFFFFFF, 0x501),
            (107, 0x9102, 0x813C, 0x3F800000, 0x502),
            (109, 0xDE1, 0, 0, 0x500),
            (0x219, 0x9100, 0x1004, 0, 0x500),
            (0x21A, 0xDE1, 0x8A48, 0x1100, 0x500),
        ):
            with self.subTest(op=op):
                event = probe(op, target, pname, bits, error)
                calls, size, _ = encode(config.ljust(268, b"\0") + event + clear_frame, 1)
                packet = struct.pack("<3I", 0x02000000 | op, target, pname)
                if op not in (106, 108):
                    packet += struct.pack("<QQ", PTR, 4 if pname == 0x1004 else 1)
                packet += bytes(16) if pname == 0x1004 else struct.pack("<I", bits)
                packet += struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error)
                self.assertIn(packet, calls)
                self.assertEqual(size, 16 * 16 * 4)
                with self.assertRaisesRegex(ValueError, "observed 0"):
                    encode(event, 1)

    def test_wrong_opcode_data_or_error_rejected(self):
        for event in (
            probe(0x219, 0x9100, 0x1004, 1234, 0x500),
            probe(107, 0, 0x2801, 1, 0x500),
            probe(108, 0, 0, 0, 0x500)[:-4],
            probe(108, 0, 0, 0, 0x500, marker=0x102),
            probe(108, 0xDE1, 0x813D, 0xFFFFFFFF, 0x500),
            probe(0x21A, 0xDE1, 0x813D, 0xFFFFFFFF, 0x501),
            probe(109, 0xDE1, 0x8A48, 0xFFFFFFFF, 0),
            probe(110, 0, 0, 0, 0x500),
        ):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "texture parameter"):
                encode(event, 1)
