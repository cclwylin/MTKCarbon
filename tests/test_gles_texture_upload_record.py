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
            for api in ("compressedtexsubimage2d", "copyteximage2d", "copytexsubimage2d"):
                name = base + mode + ".texture." + api + "_neg_level"
                self.assertEqual(cross_environment(name)[key], api)
        self.assertNotIn(key, cross_environment(base + "log.texture.teximage2d"))
        self.assertNotIn(key, cross_environment("dEQP-GLES3.functional.texture.teximage3d"))
        self.assertNotIn(key, cross_environment(
            "dEQP-GLES2.functional.texture.specification.basic_copyteximage2d.2d_alpha"))

    def test_framebuffer_copies_have_no_pixel_payload_or_extra_frame(self):
        config = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(268, b"\0")
        frame = struct.pack("<7I", 15, 0x4000, 0x100, 16, 8, 3, 1)
        image = struct.pack("<IIiIiiiiiQ", 0x02000017, 0xDE1, 1, 0x1906, 4, 2, 16, 8, 0, 0)
        sub = struct.pack("<IIiiiiiiiQ", 0x02000018, 0xDE1, 1, 2, 3, 7, 9, 8, 4, 0)

        def packet(data):
            return struct.pack("<II", 0x102, len(data)) + data

        log = config + packet(image) + packet(sub)
        calls, size, compute = encode(log + frame, 1)
        self.assertIn(image + sub, calls)
        self.assertEqual((size, compute), (512, False))
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(log, 1)
        for data in (image, sub):
            for bad in (data[:-4], data + bytes(4), data[:-8] + struct.pack("<Q", 1)):
                with self.assertRaisesRegex(ValueError, "texture copy packet"):
                    encode(config + packet(bad) + frame, 1)

    def test_copy_probes_keep_signed_arguments_and_immediate_errors(self):
        for op, args in ((0x17, struct.pack("<IiIiiiii", 0xDE1, -1, 0x1908, 1, 2, 3, 4, 1)),
                         (0x18, struct.pack("<Iiiiiiii", 0x8515, 0, -1, 2, 3, 4, 5, 6))):
            for error in (0x501, 0x506):
                log = probe(op, args, error)
                expected = struct.pack("<I", 0x02000000 | op) + args
                expected += struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error)
                self.assertEqual(texture_upload_probe(log, 0), (expected, len(log)))
            for bad in (log[:-4], probe(op, args, 0), probe(op, args + bytes(4), 0x501)):
                with self.assertRaisesRegex(ValueError, "texture probe"):
                    texture_upload_probe(bad, 0)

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
