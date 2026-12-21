"""Texture state queries must execute and reproduce one typed scalar."""

import ctypes
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_coverage import cross_environment
from gles_play import Player, Stream


class TextureQueryTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = Mock()
        self.player.ctx = SimpleNamespace(context=1, check=Mock(), fn=lambda fn, *_: getattr(self.driver, fn))

    def play(self, op, pname, value, *, target=0xDE1, pointer=123, errors=0, count=1):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = struct.pack("<IIQQQ" + ("f" if op == 0x48 else "i"),
                             target, pname, pointer, errors, count, value)
        self.player.gl(op)
        self.assertEqual(s.pos, len(s.data))

    def test_wrap_and_filter_state_uses_matching_live_type(self):
        for op, query, ctype in ((0x48, "glGetTexParameterfv", ctypes.c_float),
                                 (0x49, "glGetTexParameteriv", ctypes.c_int)):
            def live(t, p, out):
                self.assertEqual((t, p), (target, pname))
                self.assertIsInstance(out._obj, ctype)
                out._obj.value = value

            getattr(self.driver, query).side_effect = live
            for target in (0xDE1, 0x8513):
                for pname, value in ((0x2800, 0x2601), (0x2801, 0x2702),
                                     (0x2802, 0x2901), (0x2803, 0x8370)):
                    self.play(op, pname, value, target=target)
        self.assertEqual(self.player.ctx.check.call_count, 16)

    def test_invalid_queries_are_rejected_before_gl(self):
        for op in (0x48, 0x49):
            for opts in (dict(target=0), dict(target=0x8515), dict(count=0), dict(count=2),
                         dict(pointer=0), dict(errors=1)):
                with self.assertRaises(ValueError):
                    self.play(op, 0x2802, 0x2901, **opts)
            for pname, value in ((0x2800, 0x2700), (0x2802, 0x2600), (0x1004, 0x2601)):
                with self.assertRaises(ValueError):
                    self.play(op, pname, value)
        for value in (float("nan"), 9728.25):
            with self.assertRaises(ValueError):
                self.play(0x48, 0x2800, value)
        self.assertFalse(self.driver.mock_calls)

    def test_mismatched_and_unwritten_results_fail(self):
        for op, query in ((0x48, "glGetTexParameterfv"), (0x49, "glGetTexParameteriv")):
            with self.assertRaisesRegex(ValueError, "differs"):
                self.play(op, 0x2800, 0x2601)
            getattr(self.driver, query).side_effect = lambda t, p, out: setattr(out._obj, "value", 0x2600)
            with self.assertRaisesRegex(ValueError, "differs"):
                self.play(op, 0x2800, 0x2601)

    def test_driver_error_cannot_pass_with_a_matching_value(self):
        self.driver.glGetTexParameteriv.side_effect = lambda t, p, out: setattr(out._obj, "value", 0x2600)
        self.player.ctx.check.side_effect = ValueError("live query error")
        with self.assertRaisesRegex(ValueError, "live query error"):
            self.play(0x49, 0x2800, 0x2600)

    def test_probe_scope(self):
        prefix = "dEQP-GLES2.functional.state_query.texture.texture_"
        for target in ("2d", "cube_map"):
            for param in ("wrap_s", "wrap_t", "min_filter", "mag_filter"):
                for suffix in ("f", "i"):
                    name = prefix + target + "_texture_" + param + "_gettexparameter" + suffix
                    self.assertEqual(cross_environment(name)["MTK_GLES_TEXTURE_QUERY"], "1")
        for case in (name + "v", name.replace("GLES2", "GLES3"), name.replace("mag", "max"),
                     name.replace("cube_map", "3d")):
            self.assertNotIn("MTK_GLES_TEXTURE_QUERY", cross_environment(case))
