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

    def compressed_probe(self, op, args, expected, data=None, *, actual=None, query=None, minor=1):
        self.ctx.binding = {0x0D33: 16384, 0x851C: 16384, 0x88FF: 2048,
                            0x88EF: 71, 0x821B: 3, 0x821C: minor}.__getitem__
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        fmt = {0x16: "IiiiiiIi", 0x9B: "IiIiiiii", 0x9C: "IiiiiiiiIi"}[op]
        s.data = struct.pack("<" + fmt + "Q", *args, 0 if data is None else 0x10000)
        if data is not None:
            s.data += struct.pack("<Q", len(data)) + data + bytes(-len(data) % 4)
        s.data += struct.pack("<QIIQI", 1, expected, 0x0200003C, 0,
                              expected if query is None else query)
        self.driver["glGetError"].return_value = expected if actual is None else actual
        self.player.gl(op)
        self.assertEqual(s.get(), 0x0200003C)

    def test_array_dimensions_and_sizes_remain_signed(self):
        image = self.driver["glCompressedTexImage3D"]
        for params in ((-1, 0, 0, 0, 0, 0), (15, 0, 0, 0, 0, 0),
                       (0, -1, -1, -1, 0, 0), (0, 0, 0, 0, -1, 0),
                       (0, 0, 0, 0, 0, -1), (0, 16, 16, 2, 0, 256),
                       (0, 16385, 0, 0, 0, 0), (0, 0, 0, 2049, 0, 0)):
            level, *extent = params
            args = (0x8C1A, level, 0x9278, *extent)
            self.compressed_probe(0x9B, args, 0x501)
            image.assert_called_with(*args, None)
        image.reset_mock()
        for args in ((0x8C1A, 0, 0x9278, 8193, 4, 1, 0, 16),
                     (0x8C1A, 0, 0x9278, 16, 16, 2, 0, 512)):
            with self.assertRaises(ValueError):
                self.compressed_probe(0x9B, args, 0x501)
        image.assert_not_called()

    def test_cube_array_probe_uses_only_the_validated_payload(self):
        image = self.driver["glCompressedTexImage3D"]
        args = (0x9009, 0, 0x9274, 4, 6, 6, 0, 192)
        self.compressed_probe(0x9B, args, 0x501, minor=2)
        with self.assertRaisesRegex(ValueError, "unexpected compressed"):
            self.compressed_probe(0x9B, args, 0x502, minor=2)
        for data in (None, bytes(range(192))):
            self.compressed_probe(0x9B, args, 0x502, data)
            image.assert_called_with(*args, data)
        image.reset_mock()
        for size, data in ((192, bytes(96)), (95, bytes(95)), (-1, bytes(4))):
            with self.assertRaises(ValueError):
                self.compressed_probe(0x9B, (*args[:-1], size), 0x502, data)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.compressed_probe(0x9B, args, 0x502, query=0x501)
        image.assert_not_called()
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.compressed_probe(0x9B, args, 0x502, actual=0x501)

    def test_null_subimages_require_invalid_block_alignment_or_out_of_bounds(self):
        def query(target, level, pname, output):
            self.assertIn(target, (0xDE1, 0x8C1A))
            self.assertEqual(level, 0)
            output._obj.value = {0x1000: 18, 0x1001: 18, 0x8071: 1, 0x1003: 0x9278}[pname]

        self.driver["glGetTexLevelParameteriv"].side_effect = query
        for op, target in ((0x16, 0xDE1), (0x9C, 0x8C1A)):
            sub = self.driver["glCompressedTexSubImage2D" if op == 0x16 else "glCompressedTexSubImage3D"]

            def params(x, w, size):
                shape = (x, 0, w, 4) if op == 0x16 else (x, 0, 0, w, 4, 1)
                return (target, 0, *shape, 0x9278, size)

            for args, error in ((params(-4, 4, 16), 0x501), (params(0, 4, -1), 0x501),
                                (params(1, 4, 16), 0x502), (params(4, 10, 48), 0x502),
                                (params(12, 8, 32), 0x501)):
                self.compressed_probe(op, args, error)
                sub.assert_called_with(*args, None)
            sub.reset_mock()
            # A partial block at the right edge is legal and needs real data.
            for args in (params(0, 4, 16), params(16, 2, 16)):
                with self.assertRaisesRegex(ValueError, "in-bounds"):
                    self.compressed_probe(op, args, 0x502)
            sub.assert_not_called()

    def test_mapped_or_short_unpack_buffer_must_be_bound(self):
        self.ctx.buffers = {7: 71}
        self.ctx.bindings[0x88EC] = 7
        self.ctx.buffer_sizes[7] = 16
        args = (0x8C1A, 0, 0, 0, 0, 4, 4, 1, 0x9278, 16)
        with self.assertRaisesRegex(ValueError, "unpack probe"):
            self.compressed_probe(0x9C, args, 0x502)
        self.ctx.mapped = (0x88EC, 0, 16, 2)
        self.compressed_probe(0x9C, args, 0x502)
        self.driver["glMapBufferRange"].assert_called_once_with(*self.ctx.mapped)
        self.driver["glUnmapBuffer"].assert_called_once_with(0x88EC)
        self.ctx.mapped = None
        self.ctx.buffer_sizes[7] = 8
        self.compressed_probe(0x9C, args, 0x502)
        self.driver["glCompressedTexSubImage3D"].assert_called_with(*args, 0)
        self.ctx.buffers[7] = 33
        with self.assertRaisesRegex(ValueError, "unpack probe"):
            self.compressed_probe(0x9C, args, 0x502)
        with self.assertRaisesRegex(ValueError, "oversized GLES array"):
            self.compressed_probe(0x9C, args, 0x502, bytes(16))
