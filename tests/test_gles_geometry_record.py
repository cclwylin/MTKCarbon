"""Rejected geometry draws have an error result but produce no pixels."""
import struct
import unittest

from gles_coverage import cross_environment
from gles_record import encode


def probe(mode=1, first=0, count=1, clients=0):
    return struct.pack("<4IQ", 0x10E, mode, first, count, clients)


INVALID_OPERATION = struct.pack("<II", 0x10A, 0x502)
CONFIG = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(268, b"\0")
FRAME = struct.pack("<5I", 0x100, 16, 16, 3, 1)


class GeometryDrawCapture(unittest.TestCase):
    def test_only_negative_geometry_draws_opt_in(self):
        base = "dEQP-GLES31.functional.geometry_shading."
        key = "MTK_GLES_GEOMETRY_PROBE"
        self.assertEqual(cross_environment(base + "negative.type_points_primitive_lines")[key], "1")
        self.assertNotIn(key, cross_environment(base + "rendering.points"))

    def test_error_and_query_preserved_before_independent_color_clear(self):
        clear = struct.pack("<II", 15, 0x4000)
        for mode in (*range(7), *range(10, 14)):
            with self.subTest(mode=mode):
                events = CONFIG + probe(mode) + INVALID_OPERATION + clear + FRAME
                calls, size, _ = encode(events, 1)
                self.assertEqual(size, 16 * 16 * 4)
                draw = struct.pack("<4IQQI", 0x02000028, mode, 0, 1, 0, 1, 0x502)
                query = struct.pack("<IQI", 0x0200003C, 0, 0x502)
                self.assertIn(draw + query, calls)

    def test_rejection_does_not_count_as_a_draw_or_readback(self):
        events = CONFIG + probe() + INVALID_OPERATION
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(events, 1)
        with self.assertRaisesRegex(ValueError, "surface with clear or draw"):
            encode(events + FRAME, 1)

    def test_requires_immediate_invalid_operation(self):
        for tail in (b"", FRAME + INVALID_OPERATION, struct.pack("<II", 0x10A, 0),
                     struct.pack("<II", 0x10A, 0x500)):
            with self.subTest(tail=tail), self.assertRaisesRegex(ValueError, "geometry draw"):
                encode(probe() + tail, 1)

    def test_invalid_or_unbounded_draws_and_client_arrays_rejected(self):
        for event in (probe(7), probe(14), probe(count=0), probe(first=1_000_000),
                      probe(first=0xFFFFFFFF), probe(clients=1)):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "geometry draw"):
                encode(event + INVALID_OPERATION, 1)
