"""Negative CopyTex[Sub]Image2D probes must raise the recorded error on GL."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class CopyTextureProbe(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = Mock()
        self.player.ctx = SimpleNamespace(
            context=1, check=Mock(), binding=Mock(return_value=16384),
            fn=lambda name, *_: getattr(self.driver, name),
        )

    def probe(self, op, args, error, *, count=1, query=None, actual=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        fmt = "<IiIiiiii" if op == 0x17 else "<Iiiiiiii"
        s.data = struct.pack(fmt + "QI", *args, count, error)
        s.data += struct.pack("<IQI", 0x0200003C, 0, error if query is None else query)
        self.driver.glGetError.return_value = error if actual is None else actual
        self.player.gl(op)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, error))

    def test_signed_fields(self):
        image = (0x0DE1, 0, 0x1907, 0, 0, 0, 0, -1)
        sub = (0x8515, 0, -1, 0, 0, 0, 4, 4)
        self.probe(0x17, image, 0x501)
        self.driver.glCopyTexImage2D.assert_called_once_with(*image)
        self.probe(0x18, sub, 0x501)
        self.driver.glCopyTexSubImage2D.assert_called_once_with(*sub)

    def test_driver_must_match_framebuffer_and_offset_errors(self):
        args = (0x0DE1, 0, 14, 0, 0, 0, 4, 4)
        self.probe(0x18, args, 0x501)
        for actual in (0, 0x502):
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                self.probe(0x18, args, 0x506, actual=actual)
        self.assertEqual(self.driver.glGetError.call_count, 3)

    def test_reject_invalid_tags_before_dispatch(self):
        args = (0x8515, 0, 0x1907, 0, 0, 16, 17, 0)
        for count in (0, 2):
            with self.assertRaisesRegex(ValueError, "single texture copy error"):
                self.probe(0x17, args, 0x501, count=count)
        with self.assertRaisesRegex(ValueError, "invalid texture copy error"):
            self.probe(0x17, args, 0x502)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.probe(0x17, args, 0x501, query=0)
        self.driver.glCopyTexImage2D.assert_not_called()

    def test_oversize_probe_checks_real_limit_before_dispatch(self):
        for target, key in ((0x0DE1, 0x0D33), (0x8515, 0x851C)):
            args = (target, 0, 0x1907, 0, 0, 16385, 16385, 0)
            self.probe(0x17, args, 0x501)
            self.player.ctx.binding.assert_called_with(key)
            with self.assertRaisesRegex(ValueError, "unsafe texture copy size"):
                self.probe(0x17, (*args[:5], 16384, 16384, 0), 0x501)
        self.assertEqual(self.driver.glCopyTexImage2D.call_count, 2)


if __name__ == "__main__":
    unittest.main()
