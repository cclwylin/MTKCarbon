"""Signed renderbuffer samples and dimensions in GLES negative probes."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class MultisampleStorage(unittest.TestCase):
    def setUp(self):
        self.storage = Mock()
        self.get_error = Mock(return_value=0x501)
        driver = {"glRenderbufferStorageMultisample": self.storage, "glGetError": self.get_error}
        self.player = Player.__new__(Player)
        self.player.ctx = SimpleNamespace(
            binding={0x84E8: 16384}.__getitem__, check=Mock(), fn=lambda name, *_: driver[name]
        )

    def replay(self, samples, width, height, error=0x501, query=0x501):
        stream = self.player.s = Stream.__new__(Stream)
        stream.pos = 0
        stream.data = struct.pack("<IiIiiQ", 0x8D41, samples, 0x8056, width, height, bool(error))
        if error:
            stream.data += struct.pack("<I", error)
        stream.data += struct.pack("<IQI", 0x0200003C, 0, query)
        self.player.image(0xD4)
        self.assertEqual(stream.get(), 0x0200003C)

    def test_negative_arguments_and_excessive_dimensions_keep_signed_values(self):
        for samples, width, height in ((-1, 1, 1), (2, -1, 1), (-1, -1, -1),
                                       (4, 1, 16385), (4, 16385, 16385)):
            self.replay(samples, width, height)
            self.storage.assert_called_with(0x8D41, samples, 0x8056, width, height)

    def test_invalid_extent_cannot_authorize_large_or_unverified_allocations(self):
        for args in ((2, 16384, 1), (2, 8193, 8193), (65, 1, 1),
                     (2, -1, 1, 0), (2, -1, 1, 0x500), (2, 16385, 1, 0x502)):
            with self.assertRaisesRegex(ValueError, "multisample extent"):
                self.replay(*args)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.replay(-1, 1, 1, query=0)
        self.storage.assert_not_called()

    def test_live_error_must_match_capture(self):
        self.get_error.return_value = 0
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.replay(-1, 1, 1)
        self.get_error.return_value = 0x502
        self.replay(5, 1, 1, error=0x502, query=0x502)
        self.storage.assert_called_with(0x8D41, 5, 0x8056, 1, 1)
