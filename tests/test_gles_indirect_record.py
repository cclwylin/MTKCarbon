"""A rejected indirect draw has an error result, never a rendered frame."""

import struct
import unittest

from gles_coverage import cross_environment
from gles_record import PTR, encode


CONFIG = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(268, b"\0")
CLEAR = struct.pack("<II", 15, 0x4000)
FRAME = struct.pack("<5I", 0x100, 16, 16, 3, 1)


def probe(op=0xFF, mode=4, kind=0x1403, offset=0, bound=1, vao=1, capacity=20):
    return struct.pack("<4IQIIi", 0x111, op, mode, kind, offset, bound, vao, capacity)


def query(error):
    return struct.pack("<II", 0x10A, error)


class IndirectDrawCapture(unittest.TestCase):
    def test_only_negative_indirect_draws_opt_in(self):
        base = "dEQP-GLES31.functional.draw_indirect."
        key = "MTK_GLES_INDIRECT_PROBE"
        self.assertEqual(cross_environment(base + "negative.command_bad_alignment_1")[key], "1")
        self.assertNotIn(key, cross_environment(base + "negative.other"))
        self.assertNotIn(key, cross_environment(base + "compute_interop.large.arrays"))

    def test_rejected_draw_and_query_preserve_wire_arguments(self):
        cases = [
            (0x501, probe(offset=offset, capacity=20 + offset)) for offset in (1, 2, 3)
        ] + [
            (0x502, probe(offset=offset)) for offset in (4, 20, 0x7FFFFFFC, 0xFFFFFFFC)
        ] + [
            (0x502, probe(bound=0, capacity=0, offset=PTR)),
            (0x502, probe(vao=0)),
            (0x500, probe(mode=0x123)),
            (0x500, probe(kind=0x123)),
            (0x500, probe(op=0xFE, mode=0x123, kind=0, capacity=16)),
        ]
        for error, event in cases:
            with self.subTest(event=event):
                calls, size, _ = encode(CONFIG + event + query(error) + CLEAR + FRAME, 1,
                                        indirect_probe=True)
                self.assertEqual(size, 16 * 16 * 4)
                _, op, mode, kind, offset = struct.unpack_from("<4IQ", event)
                draw = struct.pack("<II", 0x02000000 | op, mode)
                if op == 0xFF:
                    draw += struct.pack("<I", kind)
                draw += struct.pack("<QQI", offset, 1, error)
                self.assertIn(draw + struct.pack("<IQI", 0x0200003C, 0, error), calls)

    def test_only_one_rejection_with_matching_immediate_error(self):
        event = probe(offset=1, capacity=21)
        checked = event + query(0x501)
        with self.assertRaisesRegex(ValueError, "unexpected GLES indirect draw"):
            encode(checked, 1)
        for log in (b"", event, checked + checked, event + CLEAR + query(0x501),
                    event + query(0), event + query(0x500), event + query(0x502)):
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "indirect draw"):
                encode(log, 1, indirect_probe=True)

    def test_rejection_cannot_initialize_a_frame(self):
        events = CONFIG + probe(offset=20) + query(0x502)
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(events, 1, indirect_probe=True)
        with self.assertRaisesRegex(ValueError, "surface with clear or draw"):
            encode(events + FRAME, 1, indirect_probe=True)

    def test_reject_unjustified_or_ambiguous_errors_and_host_addresses(self):
        for event in (probe(), probe(op=0xFE), probe(op=0xED), probe(capacity=-1),
                      probe(bound=0, capacity=0, offset=0x123456788), probe(bound=2),
                      probe(vao=2), probe(vao=0, offset=20), probe(mode=0x123, offset=20)):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "indirect draw"):
                encode(event + query(0x502), 1, indirect_probe=True)
