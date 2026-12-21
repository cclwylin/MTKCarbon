"""Rejected sampler commands must retain inputs and the real application error."""

import struct
import unittest

from gles_record import PTR, encode, shader_error_packet


class SamplerErrorRecordTests(unittest.TestCase):
    def check_packet(self, op, a, b, c, error, args):
        header = struct.pack("<I", 0x02000000 | op)
        tail = struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error)
        self.assertEqual(shader_error_packet(op, a, b, c, error), header + args + tail)

    def test_bad_counts_preserve_nullness_without_copying(self):
        for op, ptr in ((0xAE, PTR), (0xA0, 0)):
            self.check_packet(op, 0xFFFFFFFF, int(bool(ptr)), 0, 0x501, struct.pack("<IQ", 0xFFFFFFFF, ptr))
        self.check_packet(0x92, 192, 1, 0, 0x501, struct.pack("<II", 192, 1))

    def test_bad_getters_have_no_output_data(self):
        for op in (0xBE, 0xBF, 0x213, 0x214):
            self.check_packet(op, 1, 0xFFFFFFFF, 0, 0x500, struct.pack("<IIQ", 1, 0xFFFFFFFF, PTR))

    def test_vector_width_depends_on_pname(self):
        for op in (0x217, 0x218):
            self.check_packet(op, 0xFFFFFFFF, 0x1004, 0, 0x502,
                              struct.pack("<IIQQ", 0xFFFFFFFF, 0x1004, PTR, 4) + bytes(16))
        self.check_packet(0xD7, 1, 0x2802, 0xBF800000, 0x500, struct.pack("<IIQQI", 1, 0x2802, PTR, 1, 0xBF800000))
        self.check_packet(0xD8, 1, 0x1004, 0, 0x500, struct.pack("<III", 1, 0x1004, 0))

    def test_invalid_events_rejected_and_no_frames_added(self):
        for row in ((0xAE, 1, 1, 0, 0x501), (0xA0, 0xFFFFFFFF, 1, 0, 0x501),
                    (0xD6, 1, 0x2802, 0, 0x500), (0x217, 0xFFFFFFFF, 0x1004, 0, 0x501)):
            with self.assertRaisesRegex(ValueError, "sampler probe"):
                shader_error_packet(*row)
        raw = struct.pack("<7I", 0x112, 0xAE, 0xFFFFFFFF, 1, 0, 0x10A, 0x501)
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(raw, 1, shader_probe=True)
