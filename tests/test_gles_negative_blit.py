"""Blit probes require the original driver error and debug-message filter."""
import struct
import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import encode


RECTS = (-2, 0, 16, 16, 0, 0, 16, 16)


class BlitTests(unittest.TestCase):
    def setUp(self):
        self.driver = defaultdict(Mock)
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.player.ctx = SimpleNamespace(context=1, check=Mock(), fn=lambda name, *_: self.driver[name])
        self.s = self.player.s = Stream.__new__(Stream)

    def probe(self, mask, filt, error, actual=None, query=None):
        self.s.data = struct.pack("<8i2IQIIQI", *RECTS, mask, filt, 1, error,
                                  0x0200003C, 0, error if query is None else query)
        self.s.pos = 0
        self.driver["glGetError"].return_value = error if actual is None else actual
        self.player.gl(0x95)
        self.assertEqual(self.s.get("IQI"), (0x0200003C, 0, error))
        self.driver["glBlitFramebuffer"].assert_called_with(*RECTS, mask, filt)

    def test_blit_validates_wire_and_driver_errors(self):
        for args in ((1, 0x2600, 0x501), (0x4000, 0, 0x500),
                     (0x4000, 0x2600, 0x502), (0, 0x2600, 0x506)):
            self.probe(*args)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                self.probe(*args, actual=0)
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                self.probe(*args, query=0)
        with self.assertRaisesRegex(ValueError, "invalid blit error"):
            self.probe(1, 0x2600, 0x502)

    def test_debug_filter_sent_to_driver(self):
        self.s.pos = 0
        self.s.data = struct.pack("<4IQIQ", 0x8246, 0x824C, 0x1100, 0, 0, 1, 0)
        self.player.gl(0x23E)
        self.driver["glDebugMessageControl"].assert_called_once_with(0x8246, 0x824C, 0x1100, 0, None, 1)
        self.s.pos = 0
        self.s.data = struct.pack("<4IQIQ", 0x8246, 0x824C, 0x1100, 1, 42, 1, 0)
        with self.assertRaisesRegex(ValueError, "debug message IDs"):
            self.player.gl(0x23E)

    def test_recorder_preserves_immediate_error_result(self):
        config = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(268, b"\0")
        blit = struct.pack("<I8i2I", 0x109, *RECTS, 0x4000, 0x2600)
        frame = struct.pack("<7I", 15, 0x4000, 0x100, 16, 16, 3, 1)
        for error in (0, 0x502):
            pair = blit + struct.pack("<II", 0x10A, error)
            calls, _, _ = encode(config + pair + frame, 1)
            expected = struct.pack("<I", 0x02000095) + blit[4:]
            expected += struct.pack("<QI", 1, error) if error else bytes(8)
            expected += struct.pack("<IQI", 0x0200003C, 0, error)
            self.assertIn(expected, calls)
            with self.assertRaisesRegex(ValueError, "observed 0"):
                encode(pair, 1)
        for tail in (b"", frame, struct.pack("<II", 0x10A, 0x505)):
            with self.assertRaisesRegex(ValueError, "blit"):
                encode(blit + tail, 1)
