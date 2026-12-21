"""Failed shader commands must retain the error observed by the application."""

import struct
import unittest

from gles_record import PTR, encode, shader_error_packet


def event(op, a, b=0, c=0, error=0x501):
    return struct.pack("<7I", 0x112, op, a, b, c, 0x10A, error)


class ShaderErrorRecordTests(unittest.TestCase):
    def test_invalid_stage_includes_zero_return_and_application_error(self):
        raw = struct.pack("<IIQIIIQI", 0x0200001A, 0xFFFFFFFF, 1, 0x500, 0, 0x0200003C, 0, 0x500)
        self.assertEqual(shader_error_packet(26, 0xFFFFFFFF, 0, 0, 0x500), raw)

    def test_null_source_and_binary_do_not_copy_client_data(self):
        for count in (0, 0xFFFFFFFF):
            want = struct.pack("<IIIQQQIIQI", 0x02000062, 7, count, 0, 0, 1, 0x501, 0x0200003C, 0, 0x501)
            self.assertEqual(shader_error_packet(98, 7, count, 0, 0x501), want)
        want = struct.pack("<IIQQIIQIQIIQI", 0x02000061, 1, PTR, 1, 7, 0xFFFFFFFF, 0, 0,
                           1, 0x500, 0x0200003C, 0, 0x500)
        self.assertEqual(shader_error_packet(97, 7, 0xFFFFFFFF, 0, 0x500), want)

    def test_failed_compile_or_link_has_no_status_or_reflection(self):
        for op in (20, 30, 32, 89, 130, 131):
            for code in (0x501, 0x502):
                with self.subTest(op=op, error=code):
                    want = struct.pack("<IIQIIQI", 0x02000000 | op, 2, 1, code, 0x0200003C, 0, code)
                    self.assertEqual(shader_error_packet(op, 2, 0, 0, code), want)

    def test_valid_attach_can_precede_duplicate_without_creating_frames(self):
        first = event(1, 3, 4, error=0)
        duplicate = event(1, 3, 4, error=0x502)
        args = struct.pack("<III", 0x02000001, 3, 4)
        self.assertEqual(shader_error_packet(1, 3, 4, 0, 0), args + struct.pack("<QIQI", 0, 0x0200003C, 0, 0))
        self.assertEqual(shader_error_packet(1, 3, 4, 0, 0x502),
                         args + struct.pack("<QIIQI", 1, 0x502, 0x0200003C, 0, 0x502))
        with self.assertRaisesRegex(ValueError, "missing GLES shader probe"):
            encode(first, 1, shader_probe=True)
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(first + duplicate, 1, shader_probe=True)

    def test_missing_malformed_or_unattributed_error_rejected(self):
        values = event(20, 1)
        with self.assertRaisesRegex(ValueError, "shader probe"):
            encode(values, 1)
        for bad in (values[:-4], values[:20] + values, event(26, 0x8B31, error=0x500),
                    event(26, 0xFFFFFFFF), event(98, 3, 1), event(98, 2, 0xFFFFFFFF, error=0x502),
                    event(20, 0), event(89, 1, error=0), event(97, 1, 0xFFFFFFFF),
                    event(37, 1, 0), event(0xD2, 2, 0x8257, 3), event(32, 4, c=1)):
            with self.subTest(log=bad), self.assertRaisesRegex(ValueError, "shader probe"):
                encode(bad, 1, shader_probe=True)
