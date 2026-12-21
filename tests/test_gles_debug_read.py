"""Negative glReadPixels packets must never yield stale client bytes."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class DebugReadTests(unittest.TestCase):
    def probe(self, w, h, error, fmt=0x1908, typ=0x1401, *, live=None, status=0x8CD7, following=None):
        player = Player.__new__(Player)
        player.current = 1
        driver = {
            "glReadPixels": Mock(),
            "glGetError": Mock(return_value=error if live is None else live),
            "glCheckFramebufferStatus": Mock(return_value=status),
        }
        player.ctx = SimpleNamespace(
            context=1, es3=True, bindings={}, pack_read=None, check=Mock(),
            binding=lambda key: 4 if key == 0x0D05 else 0,
            fn=lambda name, *_: driver[name],
        )
        player.readbacks, player.read_rects = [], []
        packet = struct.pack("<4i2IQQI", 0, 0, w, h, fmt, typ, 123, 1, error)
        player.s = Stream.__new__(Stream)
        player.s.pos = 0
        player.s.data = packet + struct.pack("<IQI", 0x0200003C, 0, error if following is None else following)
        player.gl(92)
        self.assertEqual(player.s.get(), 0x0200003C)
        self.assertFalse(player.readbacks or player.read_rects)
        args = driver["glReadPixels"].call_args.args
        self.assertEqual(args[:6], (0, 0, w, h, fmt, typ))
        self.assertEqual(len(args[6]), 4)

    def test_error_probes_preserve_signed_sizes_and_emit_no_pixels(self):
        for w, h in ((1, -1), (-1, 1), (-1, -1)):
            self.probe(w, h, 0x501)
        self.probe(1, 1, 0x502, 0x190A, 0x8033)
        self.probe(1, 1, 0x506)

    def test_wrong_error_or_complete_attachment_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(1, -1, 0x501, live=0)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.probe(1, -1, 0x501, following=0x502)
        with self.assertRaisesRegex(ValueError, "parameters"):
            self.probe(1, 1, 0x506, status=0x8CD5)
        with self.assertRaisesRegex(ValueError, "parameters"):
            self.probe(1, 1, 0x501)
