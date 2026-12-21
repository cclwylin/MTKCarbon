"""Texture state queries must execute and reproduce the full typed result."""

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

    def test_depth_stencil_srgb_and_clamp_to_border(self):
        for op, query in ((0x48, "glGetTexParameterfv"), (0x49, "glGetTexParameteriv"),
                          (0x215, "glGetTexParameterIiv"), (0x216, "glGetTexParameterIuiv")):
            for pname, value in ((0x90EA, 0x1901), (0x90EA, 0x1902), (0x8A48, 0x8A49),
                                 (0x8A48, 0x8A4A), (0x2802, 0x812D), (0x2803, 0x812D)):
                driver = getattr(self.driver, query)
                driver.side_effect = lambda t, p, out: setattr(out._obj, "value", value)
                self.play(op, pname, value)
                self.assertEqual(driver.call_args.args[:2], (0xDE1, pname))
                with self.assertRaises(ValueError):
                    self.play(op, pname, 0)

    def test_es3_texture_targets_and_typed_queries(self):
        for op, query, scalar in (
            (0x48, "glGetTexParameterfv", ctypes.c_float),
            (0x49, "glGetTexParameteriv", ctypes.c_int),
            (0x215, "glGetTexParameterIiv", ctypes.c_int),
            (0x216, "glGetTexParameterIuiv", ctypes.c_uint),
        ):
            def live(t, p, out):
                self.assertEqual((t, p), (target, pname))
                self.assertIsInstance(out._obj, scalar)
                out._obj.value = value

            getattr(self.driver, query).side_effect = live
            for target in (0x806F, 0x8C1A, 0x9009, 0x9100, 0x9102):
                for pname, value in ((0x90EA, 0x1902), (0x90EA, 0x1901), (0x90EA, 0x1902),
                                     (0x8E42, 0x1906), (0x8E45, 1), (0x912F, 1),
                                     (0x82DF, 1), (0x813C, 0), (0x813D, 62411)):
                    self.play(op, pname, value, target=target)
                with self.assertRaisesRegex(ValueError, "differs"):
                    self.play(op, 0x813D, value - 1, target=target)
            for target in (0x806F, 0x8C1A, 0x9009):
                for pname, value in ((0x8072, 0x812D), (0x884C, 0x884E), (0x884D, 0x207),
                                     (0x813A, -1.25 if op == 0x48 else 1), (0x813B, 1000)):
                    self.play(op, pname, value, target=target)

    def test_invalid_es3_state_is_rejected_before_gl(self):
        for target, pname, value in (
            (0x9100, 0x813C, 1), (0x9102, 0x82DF, 2), (0x9100, 0x2802, 0x2901),
            (0x9102, 0x813A, 0), (0x806F, 0x8072, 0x2600), (0x9009, 0x884D, 0x208),
            (0x8C1A, 0x884C, 1), (0x9009, 0x8E44, 2), (0x806F, 0x813C, -1),
            (0x806F, 0x82DF, 1.5), (0x806F, 0x813D, 1.5), (0x8C1A, 0x912F, 2),
            (0x9009, 0x813A, float("nan")), (0x9009, 0x813B, float("inf")),
        ):
            with self.subTest(target=target, pname=pname, value=value), self.assertRaises(ValueError):
                self.play(0x48, pname, value, target=target)
        with self.assertRaises(ValueError):
            self.play(0x49, 0x912F, 1, target=0x8515)
        self.assertFalse(self.driver.mock_calls)

    def test_border_color_checks_every_channel_and_signedness(self):
        for op, query, scalar, rgba in (
            (0x48, "glGetTexParameterfv", ctypes.c_float, (0.25, 1, 0, 0.75)),
            (0x49, "glGetTexParameteriv", ctypes.c_int, (0, 2147483647, 0, 0)),
            (0x215, "glGetTexParameterIiv", ctypes.c_int, (0, -2, 3, -128)),
            (0x216, "glGetTexParameterIuiv", ctypes.c_uint, (2**32 - 1, 2, 3, 128)),
        ):
            def live(t, p, out):
                self.assertEqual((t, p), (0xDE1, 0x1004))
                self.assertIsInstance(out._obj, scalar * 4)
                out._obj[:written] = rgba[:written]

            getattr(self.driver, query).side_effect = live
            s = self.player.s = Stream.__new__(Stream)
            s.data = struct.pack("<IIQQQ", 0xDE1, 0x1004, 123, 0, 4) + bytes((scalar * 4)(*rgba))
            s.pos, written = 0, 4
            self.player.gl(op)
            self.assertEqual(s.pos, len(s.data))
            s.pos, written = 0, 3
            with self.assertRaisesRegex(ValueError, "differs"):
                self.player.gl(op)
            with self.assertRaisesRegex(ValueError, "invalid texture query output"):
                self.play(op, 0x1004, 0, count=1)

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
