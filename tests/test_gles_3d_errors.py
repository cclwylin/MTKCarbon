"""Rejected 3D transfers must be safe even if the archive misreports an error."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class Texture3DErrors(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = Mock()
        self.limits = {0x8073: 2048, 0xD33: 16384, 0x851C: 16384, 0x88FF: 2048, 0x88EF: 0}
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1, check=Mock(), binding=self.limits.__getitem__, bindings={}, mapped=None,
            buffer_sizes={}, unpack_offsets=set(), unpack_alignment=4,
            fn=lambda name, *_: getattr(self.driver, name),
        )

    def probe(self, op, args, error, *, token=0, count=None, actual=None, query=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack({0xDA: "<I6iII", 0xDD: "<I7iII", 0x9E: "<I8i"}[op], *args)
        if op != 0x9E:
            s.data += struct.pack("<Q", token)
            if token:
                s.data += bytes(8)
        s.data += struct.pack("<Q", int(bool(error)) if count is None else count)
        if error:
            s.data += struct.pack("<I", error)
        s.data += struct.pack("<IQI", 0x0200003C, 0, error if query is None else query)
        self.driver.glGetError.return_value = error if actual is None else actual
        self.player.gl(op)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, error))

    def test_signed_arguments_and_exact_driver_error(self):
        args = (0x806F, -1, 0x1908, 1, 1, 1, 0, 0x1908, 0x1401)
        self.probe(0xDA, args, 0x501)
        self.driver.glTexImage3D.assert_called_once_with(*args, None)
        for kw in (dict(query=0), dict(count=2), dict(actual=0), dict(actual=0x502)):
            with self.assertRaises(ValueError):
                self.probe(0xDA, args, 0x501, **kw)
        self.assertEqual(self.driver.glTexImage3D.call_count, 3)
        with self.assertRaisesRegex(ValueError, "texture extent"):
            self.probe(0xDA, (0x806F, 0, 0x1908, 1, 1, -1, 0, 0x1908, 0x1401), 0)

    def test_maximum_and_cube_array_limits(self):
        def allocate(target, level, w, h, d):
            self.probe(0xDA, (target, level, 0x1908, w, h, d, 0, 0x1908, 0x1401), 0x501)

        allocate(0x806F, 0, 2049, 2049, 2049)
        allocate(0x8C1A, 0, 16385, 16385, 2049)
        allocate(0x806F, 1, 1, 1, 1025)
        allocate(0x9009, 0, 1, 1, 7)
        for args in ((0x806F, 0, 2048, 2048, 2048), (0x8C1A, 0, 16384, 1, 1),
                     (0x8C1A, 1, 1, 1, 1025), (0x9009, 0, 1, 1, 6)):
            with self.assertRaises(ValueError):
                allocate(*args)
        self.assertEqual(self.driver.glTexImage3D.call_count, 4)

    def test_null_subimage_compares_actual_depth(self):
        def query(target, level, field, out):
            out._obj.value = {0x1000: 4, 0x1001: 4, 0x8071: 6, 0x1003: 0x8058}[field]

        self.driver.glGetTexLevelParameteriv.side_effect = query
        args = (0x806F, 0, 0, 0, 3, 4, 4, 4, 0x1908, 0x1401)
        self.probe(0xDD, args, 0x501)
        with self.assertRaisesRegex(ValueError, "in-bounds"):
            self.probe(0xDD, (*args[:4], 2, *args[5:]), 0x501)
        self.driver.glTexSubImage3D.assert_called_once_with(*args, None)

    def test_unpack_checks_all_slices_and_releases_mapping_on_mismatch(self):
        self.limits[0x88EF] = 17
        self.ctx.bindings[0x88EC] = 1
        self.ctx.buffer_sizes[1] = 256
        args = (0x806F, 0, 0, 0, 0, 4, 4, 4, 0x1908, 0x1401)
        self.probe(0xDD, args, 0x502, token=4)
        self.driver.glTexSubImage3D.assert_called_once_with(*args, 4)
        with self.assertRaisesRegex(ValueError, "valid unpack"):
            self.probe(0xDD, args, 0x502)
        with self.assertRaisesRegex(ValueError, "PBO range"):
            self.probe(0xDD, args, 0, token=4)
        self.probe(0xDD, args, 0)
        self.ctx.mapped = (0x88EC, 0, 32, 2)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(0xDD, args, 0x502, actual=0)
        self.driver.glMapBufferRange.assert_called_once_with(*self.ctx.mapped)
        self.driver.glUnmapBuffer.assert_called_once_with(0x88EC)
        self.limits[0x88EF] = 0
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.probe(0xDD, args, 0x502, token=3)
        self.assertEqual(self.driver.glTexSubImage3D.call_count, 3)

    def test_copy_offsets_and_framebuffer_errors(self):
        args = (0x806F, 0, 0, 0, -1, 0, 0, 4, 4)
        self.probe(0x9E, args, 0x501)
        self.driver.glCopyTexSubImage3D.assert_called_once_with(*args)
        with self.assertRaisesRegex(ValueError, "copy error"):
            self.probe(0x9E, args, 0x506)
        good = (*args[:4], 0, *args[5:])
        self.probe(0x9E, good, 0x506)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(0x9E, good, 0x506, actual=0)
