"""GLES texture probes retain application errors without manufacturing pixels."""
import struct
import unittest

from gles_coverage import cross_environment
from gles_record import encode, texture_upload_probe


def probe(op, args, error):
    return struct.pack("<II", 0x110, op) + args + struct.pack("<II", 0x10A, error)


class TextureUploadRecordTests(unittest.TestCase):
    def test_probe_selects_only_the_api_under_test(self):
        key = "MTK_GLES_TEXTURE_PROBE"
        base = "dEQP-GLES31.functional.debug.negative_coverage."
        for mode in ("callbacks", "log", "get_error"):
            name = base + mode + ".texture.compressedtexsubimage2d_neg_level"
            self.assertEqual(cross_environment(name)[key], "compressedtexsubimage2d")
        self.assertNotIn(key, cross_environment(base + "log.texture.teximage2d"))
        self.assertNotIn(key, cross_environment("dEQP-GLES3.functional.texture.teximage3d"))

    def test_failed_uploads_preserve_signed_arguments_and_pbo_offsets(self):
        for op, count in ((0x16, 8), (0x9B, 8), (0x9C, 10), (0xDA, 9), (0xDD, 10)):
            for offset, error in ((0, 0x501), (3, 0x502)):
                with self.subTest(op=op, offset=offset):
                    args = struct.pack("<Ii", 0x806F, -1 if not offset else 0)
                    args += bytes(4 * (count - 2)) + struct.pack("<Q", offset)
                    log = probe(op, args, error)
                    packet, end = texture_upload_probe(log, 0)
                    expected = struct.pack("<I", 0x02000000 | op) + args
                    if offset:
                        expected += bytes(8)  # offset into PBO, empty client blob
                    expected += struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error)
                    self.assertEqual((packet, end), (expected, len(log)))
                    with self.assertRaisesRegex(ValueError, "observed 0"):
                        encode(log, 1)

    def test_storage_success_and_copy_framebuffer_error(self):
        for op, count in ((0x21E, 5), (0x21F, 6), (0xDC, 6)):
            packet, _ = texture_upload_probe(probe(op, bytes(count * 4), 0), 0)
            self.assertEqual(packet[-24:], struct.pack("<QIQI", 0, 0x0200003C, 0, 0))
        packet, _ = texture_upload_probe(probe(0x9E, bytes(36), 0x506), 0)
        self.assertEqual(packet[-28:], struct.pack("<QIIQI", 1, 0x506, 0x0200003C, 0, 0x506))

    def test_requires_known_opcode_and_matching_immediate_error(self):
        good = probe(0x9B, bytes(40), 0x500)
        for bad in (good[:4], good[:-4], good[:-8] + bytes(8) + good[-8:],
                    probe(0xAB, bytes(40), 0x500), probe(0x9B, bytes(40), 0),
                    probe(0x9B, bytes(40), 0x506), probe(0x21E, bytes(20), 0x505)):
            with self.assertRaisesRegex(ValueError, "texture probe"):
                encode(bad, 1)
