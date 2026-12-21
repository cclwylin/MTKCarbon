"""Framebuffer invalidation packets carry an optional array and a signed rectangle."""

import struct
from collections import defaultdict
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream


class InvalidateFramebuffer(unittest.TestCase):
    def setUp(self):
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.calls = defaultdict(Mock)
        self.p.ctx = SimpleNamespace(context=1, check=Mock(), fn=lambda name, *_: self.calls[name])

    def packet(self, count, *, attachments=(), rect=(), error=0, query=None, target=0x8D40):
        s = self.p.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IiQ", target, count, int(bool(attachments)))
        if attachments:
            s.data += struct.pack(f"<Q{len(attachments)}I", len(attachments), *attachments)
        if rect:
            s.data += struct.pack("<4i", *rect)
        s.data += struct.pack("<Q", int(bool(error)))
        if error:
            s.data += struct.pack("<I", error)
        s.data += struct.pack("<IQI", 0x0200003C, 0, error if query is None else query)
        self.p.gl(0xC9 if rect else 0xC8)
        self.assertEqual(s.get(), 0x0200003C)

    def test_signed_counts_and_rectangles(self):
        self.calls["glGetError"].return_value = 0x501
        self.packet(-1, error=0x501)
        self.calls["glInvalidateFramebuffer"].assert_called_once_with(0x8D40, -1, None)
        self.packet(-1, rect=(0, 0, -1, 16), error=0x501)
        sub = self.calls["glInvalidateSubFramebuffer"]
        sub.assert_called_once_with(0x8D40, -1, None, 0, 0, -1, 16)
        self.packet(1, attachments=(0x8CE0,), rect=(0, 0, 16, -1), error=0x501)
        self.assertEqual(sub.call_args.args[3:], (0, 0, 16, -1))
        self.assertEqual(sub.call_args.args[2].raw[:4], struct.pack("<I", 0x8CE0))

    def test_successful_calls_and_zero_count(self):
        self.packet(0)
        self.calls["glInvalidateFramebuffer"].assert_called_once_with(0x8D40, 0, None)
        self.packet(2, attachments=(0x8CE0, 0x8D00), rect=(-1, -1, 3, 4))
        args = self.calls["glInvalidateSubFramebuffer"].call_args.args
        self.assertEqual(args[2].raw[:8], struct.pack("<II", 0x8CE0, 0x8D00))
        self.assertEqual(args[3:], (-1, -1, 3, 4))
        self.calls["glGetError"].assert_not_called()

    def test_reject_malformed_arrays_and_missing_errors(self):
        for count, attachments in ((-1, (0x8CE0,)), (2, (0x8CE0,)), (1, ())):
            with self.assertRaisesRegex(ValueError, "attachment count"):
                self.packet(count, attachments=attachments, error=0x501)
        with self.assertRaisesRegex(ValueError, "extent error"):
            self.packet(-1)
        with self.assertRaisesRegex(ValueError, "extent error"):
            self.packet(1, attachments=(0x8CE0,), rect=(0, 0, -1, 3), error=0x502)
        self.calls["glInvalidateFramebuffer"].assert_not_called()
        self.calls["glInvalidateSubFramebuffer"].assert_not_called()

    def test_recorded_and_live_errors_must_agree(self):
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.packet(1, target=0x405, attachments=(0x8CE0,), error=0x500, query=0)
        self.calls["glInvalidateFramebuffer"].assert_not_called()
        self.calls["glGetError"].return_value = 0x500
        self.packet(1, target=0x405, attachments=(0x8CE0,), error=0x500)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.packet(1, attachments=(0x8CE8,), error=0x502)
