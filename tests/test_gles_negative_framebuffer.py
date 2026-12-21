"""Check framebuffer probe inputs, return values and the driver's actual errors."""

import struct
import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class NegativeFramebuffer(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = defaultdict(Mock)
        self.bindings = {0x8CAA: 1, 0x8CDF: 8}
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1, fbos={1: 42}, rbos={2: 43}, textures={}, check=Mock(),
            binding=self.bindings.__getitem__, fn=lambda name, *_: self.driver[name],
        )

    def probe(self, op, args, error, *, result=b"", actual=None, query=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = args + struct.pack("<QI", 1, error) + result
        s.data += struct.pack("<IQI", 0x0200003C, 0, error if query is None else query)
        self.driver["glGetError"].return_value = error if actual is None else actual
        self.player.gl(op)
        self.assertEqual(s.get(), 0x0200003C)
        self.assertEqual(self.ctx.fbos, {1: 42})
        self.assertEqual(self.ctx.rbos, {2: 43})

    def test_names_do_not_generate_or_delete_objects(self):
        for op, name in ((50, "glGenFramebuffers"), (29, "glDeleteFramebuffers"),
                         (51, "glGenRenderbuffers"), (31, "glDeleteRenderbuffers")):
            self.probe(op, struct.pack("<iQ", -1, 0), 0x501)
            self.driver[name].assert_called_once_with(-1, None)
            with self.assertRaisesRegex(ValueError, "buffer count"):
                self.probe(op, struct.pack("<iQ", -1, 1), 0x501)

    def test_bind_error_preserves_namespace(self):
        for op, name, target in ((4, "glBindFramebuffer", 0x8D41),
                                 (5, "glBindRenderbuffer", 0x8D40)):
            self.probe(op, struct.pack("<II", target, 0), 0x500)
            self.driver[name].assert_called_once_with(target, 0)
            with self.assertRaisesRegex(ValueError, "binding error"):
                self.probe(op, struct.pack("<II", target, 9), 0x500)
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                self.probe(op, struct.pack("<II", target, 0), 0x500, query=0)

    def test_check_status_requires_zero_on_error(self):
        args = struct.pack("<I", 0xFFFFFFFF)
        driver = self.driver["glCheckFramebufferStatus"]
        driver.return_value = 0
        self.probe(14, args, 0x500, result=bytes(4))
        driver.assert_called_once_with(0xFFFFFFFF)
        with self.assertRaisesRegex(ValueError, "framebuffer status"):
            self.probe(14, args, 0x500, result=struct.pack("<I", 0x8CD5))
        driver.return_value = 0x8CD5
        with self.assertRaisesRegex(ValueError, "returned success"):
            self.probe(14, args, 0x500, result=bytes(4))

    def test_read_buffer_error_depends_on_read_binding_and_limit(self):
        self.probe(0xD3, struct.pack("<I", 0x404), 0x500)
        for src in (0x405, 0x8CE8, 0x8CFF):
            self.probe(0xD3, struct.pack("<I", src), 0x502)
        with self.assertRaisesRegex(ValueError, "valid color"):
            self.probe(0xD3, struct.pack("<I", 0x8CE7), 0x502)
        self.bindings[0x8CAA] = 0
        self.probe(0xD3, struct.pack("<I", 0x8CE0), 0x502)
        with self.assertRaisesRegex(ValueError, "valid default"):
            self.probe(0xD3, struct.pack("<I", 0x405), 0x502)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(0xD3, struct.pack("<I", 0x8CE0), 0x502, actual=0)

    def test_failed_attachments_preserve_tracked_images(self):
        self.ctx.attach_2d = Mock()
        self.ctx.textures = {1: 51}
        self.probe(0x1AF, struct.pack("<IIIi", 0xFFFFFFFF, 0x8CE0, 1, 0), 0x500)
        self.driver["glFramebufferTexture"].assert_called_once_with(0xFFFFFFFF, 0x8CE0, 51, 0)
        self.probe(0x2F, struct.pack("<IIIIi", 0x8D40, 0x8CE0, 0xDE1, 1, -1), 0x501)
        self.driver["glFramebufferTexture2D"].assert_called_once_with(0x8D40, 0x8CE0, 0xDE1, 51, -1)
        self.probe(0x2E, struct.pack("<IIII", 0x8D40, 0x8CE0, 0xFFFFFFFF, 2), 0x500)
        self.driver["glFramebufferRenderbuffer"].assert_called_once_with(0x8D40, 0x8CE0, 0xFFFFFFFF, 43)
        self.ctx.attach_2d.assert_not_called()

    def test_missing_texture_requires_unused_live_name_and_matching_error(self):
        args = struct.pack("<IIIi", 0x8D40, 0x8CE0, 29, 0)
        self.driver["glIsTexture"].return_value = 0
        self.probe(0x1AF, args, 0x501)
        self.driver["glFramebufferTexture"].assert_called_once_with(0x8D40, 0x8CE0, 0xFFFFFFFF, 0)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(0x1AF, args, 0x501, actual=0)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.probe(0x1AF, args, 0x501, query=0x502)
        self.driver["glIsTexture"].return_value = 1
        with self.assertRaisesRegex(ValueError, "unknown attachment"):
            self.probe(0x1AF, args, 0x501)

    def test_rejected_renderbuffer_extent_requires_live_limit(self):
        self.bindings[0x84E8] = 16384
        storage = self.driver["glRenderbufferStorage"]
        for w, h in ((-1, 1), (1, -1), (16385, 16385)):
            self.probe(0x5E, struct.pack("<IIii", 0x8D41, 0x8056, w, h), 0x501)
            storage.assert_called_with(0x8D41, 0x8056, w, h)
        storage.reset_mock()
        for width, error in ((16384, 0x501), (0, 0x501), (-1, 0x500)):
            with self.assertRaisesRegex(ValueError, "renderbuffer extent"):
                self.probe(0x5E, struct.pack("<IIii", 0x8D41, 0x8056, width, 1), error)
        storage.assert_not_called()
