"""Only dispatch a rejected texture transfer when its payload is safe."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class Image2DErrors(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.driver = Mock()
        self.ctx = self.player.ctx = SimpleNamespace(
            check=Mock(), binding=Mock(return_value=16384), bindings={}, mapped=None,
            buffer_sizes={}, unpack_offsets={}, unpack_alignment=4, levels_2d={},
            fn=lambda name, *_: getattr(self.driver, name),
        )

    def probe(self, op, args, error, *, count=1, token=0, actual=None, query=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<I5iIIQ", *args, token)
        if token:
            s.data += bytes(8)
        s.data += struct.pack("<QIIQI", count, error, 0x0200003C, 0,
                              error if query is None else query)
        self.driver.glGetError.return_value = error if actual is None else actual
        self.player.image(op)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, error))

    def test_rejected_storage_preserves_levels_and_signed_fields(self):
        args = (0xDE1, -1, 0x1907, 1, 1, 0, 0x1907, 0x1401)
        self.probe(0x69, args, 0x501)
        self.driver.glTexImage2D.assert_called_once_with(*args, None)
        self.assertFalse(self.ctx.levels_2d)
        for kw in (dict(actual=0), dict(actual=0x502), dict(query=0), dict(count=2)):
            with self.assertRaises(ValueError):
                self.probe(0x69, args, 0x501, **kw)
        self.assertEqual(self.driver.glTexImage2D.call_count, 3)

    def test_no_allocations_above_cap_even_with_error_tag(self):
        for target, limit in ((0xDE1, 0xD33), (0x8515, 0x851C)):
            args = (target, 0, 0x1907, 16385, 16385, 0, 0x1907, 0x1401)
            self.probe(0x69, args, 0x501)
            self.ctx.binding.assert_called_with(limit)
            with self.assertRaisesRegex(ValueError, "unsafe texture"):
                self.probe(0x69, (*args[:3], 16384, 16384, *args[5:]), 0x501)
        self.assertEqual(self.driver.glTexImage2D.call_count, 2)

    def test_fbo_format_probes_require_live_error_and_preserve_storage(self):
        self.ctx.levels_2d[16384] = {0: (32, 32)}
        for internal, fmt, kind, error in (
                (0x1907, 0x1907, 0x8C3B, 0x502), (0x81A7, 0x1902, 0x1405, 0x502),
                (0x8C40, 0x8C40, 0x1401, 0x500), (0x8C42, 0x8C42, 0x1401, 0x500)):
            args = (0xDE1, 0, internal, 64, 64, 0, fmt, kind)
            self.probe(0x69, args, error)
            self.driver.glTexImage2D.assert_called_with(*args, None)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                self.probe(0x69, args, error, actual=0)
            with self.assertRaisesRegex(ValueError, "unexpected texture probe error"):
                self.probe(0x69, args, error ^ 2)
            self.assertEqual(self.ctx.levels_2d, {16384: {0: (32, 32)}})
        self.assertEqual(self.driver.glTexImage2D.call_count, 8)

    def test_core_fbo_formats_are_not_rejected_probes(self):
        for internal, fmt, kind in (
                (0x8C3A, 0x1907, 0x8C3B), (0x1907, 0x1907, 0x1401),
                (0x81A6, 0x1902, 0x1405), (0x8CAC, 0x1902, 0x1406),
                (0x8C41, 0x1907, 0x1401), (0x8C43, 0x1908, 0x1401)):
            with self.assertRaisesRegex(ValueError, "unexpected texture probe"):
                self.probe(0x69, (0xDE1, 0, internal, 64, 64, 0, fmt, kind), 0x502)
        self.driver.glTexImage2D.assert_not_called()

    def test_reject_in_bounds_null_subimage_before_dispatch(self):
        def query(target, level, field, result):
            result._obj.value = {0x1000: 32, 0x1001: 32, 0x1003: 0x1908}[field]

        self.driver.glGetTexLevelParameteriv.side_effect = query
        args = (0xDE1, 0, 30, 0, 4, 4, 0x1908, 0x1401)
        self.probe(0x6E, args, 0x501)
        with self.assertRaisesRegex(ValueError, "in-bounds"):
            self.probe(0x6E, (*args[:2], 28, *args[3:]), 0x501)
        self.driver.glTexSubImage2D.assert_called_once_with(*args, None)

    def test_pbo_offset_and_temporary_mapping(self):
        self.ctx.bindings[0x88EC] = 1
        self.ctx.buffer_sizes[1] = 64
        args = (0xDE1, 0, 0, 0, 4, 4, 0x1908, 0x8033)
        self.probe(0x6E, args, 0x502, token=3)
        self.driver.glTexSubImage2D.assert_called_once_with(*args, 3)
        with self.assertRaisesRegex(ValueError, "valid unpack"):
            self.probe(0x6E, args, 0x502, token=2)
        self.ctx.mapped = (0x88EC, 0, 32, 2)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(0x6E, args, 0x502, actual=0)
        self.driver.glMapBufferRange.assert_called_once_with(*self.ctx.mapped)
        self.driver.glUnmapBuffer.assert_called_once_with(0x88EC)
        self.ctx.binding.return_value = 0
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.probe(0x6E, args, 0x502, token=3)
        self.assertEqual(self.driver.glTexSubImage2D.call_count, 2)


if __name__ == "__main__":
    unittest.main()
