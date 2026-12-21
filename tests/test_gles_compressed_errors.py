"""Replay compressed image rejection probes without reading a client pointer."""

from collections import defaultdict
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream


class CompressedImageErrors(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = defaultdict(Mock)
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1, bindings={}, buffer_sizes={}, mapped=None, unpack_offsets=False,
            check=Mock(), binding={0x851C: 16384, 0x0D33: 16384}.__getitem__,
            fn=lambda name, *_: self.driver[name],
        )
        self.upload = self.driver["glCompressedTexImage2D"]

    def probe(self, args, error=0x501, *, actual=None, query=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IiIiiiiQQIIQI", *args, 0, 1, error, 0x0200003C, 0,
                             error if query is None else query)
        self.driver["glGetError"].return_value = error if actual is None else actual
        self.player.gl(0x15)
        self.assertEqual(s.get(), 0x0200003C)
        self.upload.assert_called_with(*args, None)

    def test_enum_and_signed_dimensions(self):
        self.probe((0x8513, 0, 0x9278, 0, 0, 0, 0), 0x500)
        self.probe((0xDE1, 0, 0x1908, 0, 0, 0, 0), 0x500)
        for params in ((-1, 0, 0, 0, 0), (15, 0, 0, 0, 0), (0, -1, 0, 0, 0),
                       (0, 0, 0, -1, 0), (0, 0, 0, 0, -1), (0, 1, 2, 0, 8)):
            level, *shape = params
            self.probe((0x8515, level, 0x9270, *shape))

    def test_oversize_requires_rejected_dimensions_and_no_payload(self):
        self.probe((0xDE1, 0, 0x9278, 16385, 16385, 0, 268566544))
        with self.assertRaisesRegex(ValueError, "oversized"):
            self.probe((0xDE1, 0, 0x9278, 1, 1, 0, 268566544))
        s = self.player.s
        s.pos = 0
        s.data = struct.pack("<IiIiiiiQ", 0xDE1, 0, 0x9278, 16385, 16385, 0, 268566544, 1)
        with self.assertRaisesRegex(ValueError, "oversized"):
            self.player.gl(0x15)
        self.upload.assert_called_once()

    def test_eac_etc2_and_astc_block_sizes(self):
        for fmt, block in ((0x9270, 8), (0x9272, 16), (0x9274, 8), (0x9279, 16),
                           (0x93B0, 16), (0x93DD, 16)):
            self.probe((0xDE1, 0, fmt, 1, 1, 0, block - 1))
            with self.assertRaisesRegex(ValueError, "valid compressed"):
                self.probe((0xDE1, 0, fmt, 1, 1, 0, block))

    def test_expected_driver_and_recorded_query_must_agree(self):
        args = (0xDE1, 0, 0x9270, 1, 1, 0, 7)
        with self.assertRaisesRegex(ValueError, "unexpected compressed"):
            self.probe(args, 0x502)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.probe(args, query=0)
        self.upload.assert_not_called()
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(args, actual=0)

    def test_unpack_mapping_is_live_only_during_probe(self):
        self.ctx.bindings[0x88EC] = 7
        self.ctx.buffer_sizes[7] = 64
        args = (0xDE1, 0, 0x9274, 4, 4, 0, 8)
        self.probe((0xDE1, 0, 0x9274, 16, 16, 0, 128), 0x502)
        with self.assertRaisesRegex(ValueError, "valid compressed"):
            self.probe(args, 0x502)
        self.ctx.mapped = (0x88EC, 0, 32, 2)
        self.probe(args, 0x502)
        self.driver["glMapBufferRange"].assert_called_once_with(0x88EC, 0, 32, 2)
        self.driver["glUnmapBuffer"].assert_called_once_with(0x88EC)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(args, 0x502, actual=0)
        self.assertEqual(self.driver["glUnmapBuffer"].call_count, 2)
        self.assertEqual(self.ctx.mapped, (0x88EC, 0, 32, 2))

    def test_empty_mipmap_base_level_has_no_payload_or_error(self):
        args = (0xDE1, 0, 0x9278, 0, 0, 0, 0)
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IiIiiiiQQ", *args, 0, 0)
        self.player.gl(0x15)
        self.upload.assert_called_once_with(*args, None)
        self.assertEqual(s.pos, len(s.data))

    def test_successful_client_payload_is_preserved(self):
        args = (0xDE1, 0, 0x9274, 4, 4, 0, 8)
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IiIiiiiQQ8sQ", *args, 1, 8, b"abcdefgh", 0)
        self.player.gl(0x15)
        self.upload.assert_called_once_with(*args, b"abcdefgh")
        self.assertEqual(s.pos, len(s.data))
