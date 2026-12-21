"""Buffer storage follows the GL object when its binding target changes."""
import ctypes
import os
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream


class ReboundBuffers(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.player = Player.__new__(Player)
        self.player.ssbo = []
        self.player.buffer_upload = None
        self.player.mixed = False
        self.ctx = self.player.ctx = SimpleNamespace(
            bindings={target: 7 for target in (0x88EB, 0x88EC, 0x8A11, 0x8893)},
            buffer_data={}, buffer_sizes={}, index_bounds={}, pack_read=None, mapped=None,
            fn=lambda name, *args: getattr(self.driver, name),
        )

    def replay(self, op, payload):
        with patch("gles_play._read", return_value=([payload + b"next"], {})):
            self.player.s = Stream("in-memory")
        self.player.buffers(op)
        self.assertEqual(self.player.s.take(4), b"next")

    def upload(self, target, offset=2):
        self.replay(13, struct.pack("<IqqQQ4sQ", target, offset, 4, 1, 4, b"1234", 0))

    def test_subdata_through_rebound_object_invalidates_bounds(self):
        for target in (0x88EB, 0x88EC, 0x8A11):
            with self.subTest(target=target):
                self.replay(12, struct.pack("<IqQQ8sIQ", target, 8, 1, 8, b"abcdefgh", 0x88E4, 0))
                self.ctx.index_bounds[7] = {}
                self.upload(0x8893)
                self.assertEqual(self.ctx.buffer_data[7], b"ab1234gh")
                self.assertNotIn(7, self.ctx.index_bounds)
                self.replay(12, struct.pack("<IqQIQ", target, 8, 0, 0x88E4, 0))
                self.upload(0x8893, 4)
                self.assertEqual(self.ctx.buffer_data[7], bytes(4) + b"1234")

    def test_invalid_subdata_does_not_reach_gl(self):
        self.replay(12, struct.pack("<IqQIQ", 0x88EC, 8, 0, 0x88E4, 0))
        for offset in (-1, 5):
            with self.assertRaisesRegex(ValueError, "buffer subrange"):
                self.upload(0x8893, offset)
        self.driver.glBufferSubData.assert_not_called()

    def read(self, captured=b"", *, actual=b"1234", offset=2, token=1, access=1,
             unmap=1, target=0x88EB, check=False):
        self.ctx.buffer_data[7] = b"ab1234gh"
        self.ctx.buffer_sizes[7] = 8
        live = ctypes.create_string_buffer(actual)
        self.driver.glMapBufferRange.return_value = ctypes.addressof(live)
        self.driver.glUnmapBuffer.return_value = unmap
        data = struct.pack("<IqqIQQQ", 0x88EB, offset, 4, access, 0, token, len(captured))
        data += captured + bytes(-len(captured) % 4)
        if check:
            data += struct.pack("<IQI", 0x0200003C, 0, 0)
        data += struct.pack("<IIQQI", 0x02000311, target, 0, 0, 1)
        with patch.dict(os.environ, MTK_GLES_BUFFER_READ="1"):
            self.replay(0xCF, data)

    def test_reads_live_mapping_with_or_without_capture(self):
        self.read(b"1234", check=True)
        self.assertEqual(self.player.ssbo, [b"1234"])
        self.assertTrue(self.player.mixed)
        self.driver.glMapBufferRange.assert_called_once_with(0x88EB, 2, 4, 1)
        self.driver.glUnmapBuffer.assert_called_once_with(0x88EB)
        with self.assertRaises(ValueError):
            self.read()
        self.player.ssbo.clear()
        self.read()
        self.assertEqual(self.player.ssbo, [b"1234"])

    def test_invalid_or_inconsistent_mapping_never_publishes_bytes(self):
        for opts in (dict(captured=b"1235"), dict(actual=b"1235", captured=b"1235"),
                     dict(captured=b"12"), dict(offset=5), dict(token=0),
                     dict(access=2), dict(unmap=0), dict(target=0x8A11)):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.read(**opts)
            self.assertEqual(self.player.ssbo, [])

    def mapped_store(self):
        data = (bytes(range(256)) * 4)[:1019]
        self.ctx.buffer_sizes[7] = len(data)
        self.ctx.buffer_data[7] = bytes(len(data))
        self.ctx.index_bounds[7] = {}
        live = ctypes.create_string_buffer(len(data))
        self.driver.glMapBufferRange.side_effect = (
            lambda target, offset, length, access: ctypes.addressof(live) + offset
        )
        self.driver.glUnmapBuffer.return_value = 1
        return data, live

    def mapping(self, access, upload=b"", *, offset=0, length=1019, captured=b"",
                target=0x88EB, check=None, unmap=1, errors=0):
        def blob(data):
            return struct.pack("<Q", len(data)) + data + bytes(-len(data) % 4)
        packet = struct.pack("<IqqIQQ", target, offset, length, access, 0, 1) + blob(captured)
        if check is not None:
            packet += struct.pack("<IQI", 0x0200003C, 0, check)
        packet += struct.pack("<II", 0x02000311, target) + blob(upload) + struct.pack("<QI", errors, unmap)
        with patch.dict(os.environ, MTK_GLES_BUFFER_READ="1", MTK_GLES_BUFFER_UPLOAD="map_write"):
            self.replay(0xCF, packet)

    def test_write_map_then_partial_live_read(self):
        data, live = self.mapped_store()
        self.mapping(2, data, check=0)
        self.assertEqual(live.raw, data)
        self.assertEqual(self.ctx.buffer_data[7], data)
        self.assertNotIn(7, self.ctx.index_bounds)
        self.assertEqual(self.player.ssbo, [])
        self.mapping(1, offset=17, length=501, captured=data[17:518], check=0)
        self.assertEqual(self.player.ssbo, [data[17:518]])
        self.assertEqual(self.driver.glUnmapBuffer.call_count, 2)
        with self.assertRaises(ValueError):
            self.mapping(1)

    def test_write_map_requires_one_successful_full_upload(self):
        data, live = self.mapped_store()
        for args, opts in (
            ((1,), {}), ((6, data), {}), ((2, data), dict(captured=data)),
            ((2, data[:-1]), dict(offset=1, length=1018)), ((2, data[:-1]), dict(length=1018)),
            ((2, data[:-1]), {}), ((2, data + b"x"), {}), ((2, data), dict(check=0x502)),
            ((2, data), dict(unmap=0)), ((2, data), dict(errors=1)),
        ):
            with self.subTest(access=args[0], opts=opts), self.assertRaises(ValueError):
                self.mapping(*args, **opts)
        self.driver.glMapBufferRange.assert_not_called()
        self.driver.glUnmapBuffer.return_value = 0
        with self.assertRaises(ValueError):
            self.mapping(2, data)
        self.assertEqual(self.ctx.buffer_data[7], bytes(len(data)))
        self.assertIsNone(self.player.buffer_upload)

    def test_write_map_checks_object_capture_and_device_before_full_read(self):
        data, live = self.mapped_store()
        self.mapping(2, data)
        with self.assertRaises(ValueError):
            self.mapping(2, data)
        with self.assertRaises(ValueError):
            self.mapping(1, target=0x8A11)
        self.ctx.bindings[0x88EB] = 8
        self.ctx.buffer_data[8] = self.ctx.buffer_data[7]
        self.ctx.buffer_sizes[8] = len(data)
        with self.assertRaises(ValueError):
            self.mapping(1)
        self.ctx.bindings[0x88EB] = 7
        with self.assertRaises(ValueError):
            self.mapping(1, captured=bytes(len(data)))
        live[0] = b"x"
        with self.assertRaises(ValueError):
            self.mapping(1, captured=live.raw)
        self.assertEqual(self.player.ssbo, [])
        live[0] = data[:1]
        self.mapping(1)
        self.assertEqual(self.player.ssbo, [data])
