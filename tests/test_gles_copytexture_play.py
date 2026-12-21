"""Replay framebuffer copies, preserving source and destination rectangles."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class TextureCopyReplay(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = Mock()
        self.bindings = {0x8069: 7, 0x8514: 8, 0x0D33: 16384, 0x851C: 8192}
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1, check=Mock(), binding=self.bindings.__getitem__,
            textures={1: 7, 2: 8}, levels_2d={}, color_extent=lambda: (160, 90),
            fn=lambda name, *_: getattr(self.driver, name),
        )

    def copy(self, op, args):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        fmt = "<IiIiiiii" if op == 0x17 else "<Iiiiiiii"
        s.data = struct.pack(fmt + "QI", *args, 0, 0x0200003C)
        self.player.gl(op)
        self.assertEqual(s.get(), 0x0200003C)

    def test_image_copy_defines_live_mip_and_keeps_attached_levels(self):
        levels = self.ctx.levels_2d[7] = {0: (128, 64)}
        for internal in (0x1906, 0x1907, 0x1908, 0x1909, 0x190A):
            args = (0xDE1, 1, internal, 44, 34, 64, 32, 0)
            self.copy(0x17, args)
            self.driver.glCopyTexImage2D.assert_called_with(*args)
        self.assertEqual(levels, {0: (128, 64), 1: (64, 32)})

    def test_subimage_preserves_allocation_and_offsets(self):
        self.ctx.levels_2d[7] = {1: (64, 32)}
        args = (0xDE1, 1, 8, 16, 72, 66, 56, 16)
        self.copy(0x18, args)
        self.driver.glCopyTexSubImage2D.assert_called_once_with(*args)
        self.assertEqual(self.ctx.levels_2d, {7: {1: (64, 32)}})
        for dx, dy in ((-1, 0), (9, 16), (8, 17), (0, -1)):
            with self.assertRaisesRegex(ValueError, "outside destination"):
                self.copy(0x18, (*args[:2], dx, dy, *args[4:]))
        self.driver.glCopyTexSubImage2D.assert_called_once()

    def test_cube_faces_take_square_images_and_rectangular_updates(self):
        for face in range(0x8515, 0x851B):
            image = (face, 0, 0x1908, 14, 20, 64, 64, 0)
            part = (face, 0, 1, 2, 150, 83, 10, 7)
            self.copy(0x17, image)
            self.copy(0x18, part)
            self.driver.glCopyTexImage2D.assert_called_with(*image)
            self.driver.glCopyTexSubImage2D.assert_called_with(*part)
        self.assertEqual(self.ctx.levels_2d, {})

    def test_invalid_rectangles_formats_levels_or_bindings_do_not_dispatch(self):
        args = (0xDE1, 0, 0x1906, 30, 5, 128, 64, 0)
        for index, value in ((0, 0x8513), (0, 0x8515), (1, -1), (1, 14), (2, 0),
                             (3, -1), (3, 33), (4, 27), (5, 8193), (6, -1), (7, 1)):
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                self.copy(0x17, (*args[:index], value, *args[index + 1:]))
        for value in (0, 9):
            self.bindings[0x8069] = value
            with self.assertRaisesRegex(ValueError, "missing texture"):
                self.copy(0x17, args)
        self.driver.glCopyTexImage2D.assert_not_called()

    def test_driver_failure_does_not_replace_existing_mip(self):
        self.ctx.levels_2d[7] = {0: (16, 16)}
        self.ctx.check.side_effect = ValueError("GL error")
        with self.assertRaisesRegex(ValueError, "GL error"):
            self.copy(0x17, (0xDE1, 0, 0x1906, 30, 5, 128, 64, 0))
        self.assertEqual(self.ctx.levels_2d[7], {0: (16, 16)})
