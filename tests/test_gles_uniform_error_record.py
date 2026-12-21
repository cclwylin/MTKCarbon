"""The recorder must keep the application's negative uniform probes and real GL results."""

import struct
import unittest

from gles_record import PTR, encode, uniform_probe_packet


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)


def event(program, op, location, values, error):
    body = words(0x02000000 | op, location & 0xFFFFFFFF, *values, 0, 0)
    return words(0x113, program, 0x102, len(body)) + body + words(0x10A, error)


class UniformErrorRecordTests(unittest.TestCase):
    def check(self, program, op, location, values, error, locations=None):
        raw = event(program, op, location, values, error)
        packet, end, rejected = uniform_probe_packet(raw, 0, locations or {})
        trailer = words(1, 0, error) if error else words(0, 0)
        self.assertEqual(packet, raw[16:-16] + trailer + words(0x0200003C, 0, 0, error))
        self.assertEqual((end, rejected), (len(raw), bool(error)))

    def test_minus_one_depends_on_current_program(self):
        for program, error in ((0, 0x502), (17, 0)):
            self.check(program, 0x6F, -1, (0,), error)
            self.check(program, 0xE0, -1, (1, PTR, 0, 1, 0, 0), error)
            with self.assertRaises(ValueError):
                uniform_probe_packet(event(program, 0x6F, -1, (0,), error ^ 0x502), 0, {})
        self.check(17, 0x7B, -2, (0,) * 4, 0x502)

    def test_matrix_width_count_and_type(self):
        locations = {(17, 8): b"mat4_v"}
        for width, count, op, error in ((16, 1, 0x81, 0), (16, 2, 0x81, 0x502), (12, 1, 0xED, 0x502)):
            n = width * count
            self.check(17, op, 8, (count, 0, PTR, 0, n, 0) + (0,) * n, error, locations)
        values = (1, 0, PTR, 0, 16, 0) + (0,) * 16
        for index in (0, 1, 2, 4, 6):
            args = list(values)
            args[index] += 1
            with self.assertRaises(ValueError):
                uniform_probe_packet(event(17, 0x81, 8, args, 0), 0, locations)

    def test_errors_require_matching_query_and_location(self):
        active = {(17, 8): b"vec4_v"}
        self.check(17, 0x7B, 8, (0,) * 4, 0, active)
        self.check(17, 0x7D, 8, (0,) * 4, 0x502, active)
        raw = event(17, 0x71, 8, (0,), 0x502)
        for bad in (raw[:-1], raw[:-8] + words(0x105, 0x502), raw[:-4] + words(0x501),
                    event(17, 0x71, 9, (0,), 0x502), event(19, 0x71, 8, (0,), 0x502),
                    event(17, 0x70, -2, (2, PTR, 0, 2, 0, 0, 0), 0x502),
                    event(0, 0x70, -1, (2, PTR, 0, 2, 0, 0, 0), 0x502)):
            with self.assertRaises(ValueError):
                uniform_probe_packet(bad, 0, active)

    def test_no_synthetic_frame_and_no_unverified_probe(self):
        location = words(0x102, 44, 0x0200004A, 17, PTR, 0, 6, 0) + b"vec4_v\0\0" + words(0, 0, 8)
        invalid = event(17, 0x71, 8, (0,), 0x502)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(location + invalid, 1, uniform_probe=True)
        for raw in (location, invalid, location.replace(b"vec4_v", b"other_") + invalid,
                    location + event(17, 0x7B, 8, (0,) * 4, 0)):
            with self.assertRaisesRegex(ValueError, "uniform"):
                encode(raw, 1, uniform_probe=True)
        with self.assertRaisesRegex(ValueError, "unexpected GLES uniform probe"):
            encode(invalid, 1)
