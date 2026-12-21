"""Check the swap readback policy with the real decoder and a one-pixel driver."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from gles_play import Context, play, play_with_format
from gles_record import DISPLAY, OK, PTR, SURFACE, egl, metadata, pack, setup


SETUP = setup(1, 1, 3, b"".join(pack("II", k, 8) for k in range(0x3021, 0x3025)))
SWAP = egl(20, "QQII", DISPLAY, SURFACE, OK, 1)
FLUSH = pack("IQ", 0x0200002D, 0)
FINISH = pack("IQ", 0x0200002C, 0)


def dispatch(x):
    return pack("4IQ", 0x020000FC, x, 1, 1, 0)


def recorded_read(fmt=0x1908):
    return pack("7IQQQ", 0x0200005C, 0, 0, 1, 1, fmt, 0x1401, PTR, 0, 0)


class Pixel(Context):
    def __init__(self):
        self.context = self.pack_read = None
        self.bindings = {}
        self.driver = Mock()
        self.driver.glGetError.return_value = 0
        self.driver.eglSwapBuffers.return_value = True
        self.driver.glReadPixels.side_effect = self.pixels

    def start(self, width, height, version, attrs):
        self.width, self.height = width, height
        self.display, self.surface, self.context = DISPLAY, SURFACE, True

    def fn(self, name, *signature):
        return getattr(self.driver, name)

    def binding(self, key):
        return 4 if key == 0xD05 else 0

    def color_extent(self):
        return self.width, self.height

    def pixels(self, x, y, w, h, fmt, typ, dst):
        dst.raw = bytes((*self.driver.glDispatchCompute.call_args.args, 255))

    def close(self):
        self.context = None


class GLESLastOnlyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name, "source.pvrcbn")
        self.ctx = Pixel()
        self.driver = self.ctx.driver
        ctx = patch("gles_play.Context", return_value=self.ctx)
        ctx.start()
        self.addCleanup(ctx.stop)

    def write(self, commands):
        calls = SETUP + commands
        self.src.write_bytes(metadata() + pack("I", len(calls)) + calls)

    def test_reads_before_last_swap_and_replays_trailing_commands(self):
        self.write(dispatch(1) + FLUSH + SWAP + dispatch(2) + SWAP + FINISH)
        self.assertEqual(play_with_format(self.src, 2, last_only=True),
                         (bytes((2, 1, 1, 255)), "RGBA8"))
        calls = [name for name, _, _ in self.driver.mock_calls if name != "glGetError"]
        self.assertEqual(calls, [
            "glDispatchCompute", "glFlush", "eglSwapBuffers",
            "glDispatchCompute", "glReadPixels", "eglSwapBuffers", "glFinish",
        ])
        self.assertIsNone(self.ctx.context)

    def test_single_swap_is_also_the_final_swap(self):
        self.write(dispatch(1) + SWAP)
        self.assertEqual(play_with_format(self.src, last_only=True),
                         (bytes((1, 1, 1, 255)), "RGBA8"))
        self.assertEqual(self.driver.glReadPixels.call_count, 1)
        self.driver.eglSwapBuffers.assert_called_once_with(DISPLAY, SURFACE)

    def test_default_keeps_all_frames(self):
        self.write(dispatch(1) + SWAP + dispatch(2) + SWAP)
        self.assertEqual(play(self.src, 2), bytes((1, 1, 1, 255, 2, 1, 1, 255)))
        self.assertEqual(self.driver.glReadPixels.call_count, 2)
        self.assertEqual(self.driver.eglSwapBuffers.call_count, 2)

    def test_captured_reads_are_preserved(self):
        self.write(dispatch(1) + recorded_read() + SWAP + dispatch(2) + SWAP)
        self.assertEqual(play_with_format(self.src, 2, last_only=True)[0],
                         bytes((2, 1, 1, 255)))
        self.assertEqual(self.driver.glReadPixels.call_count, 2)

    def test_count_mismatch_rejects_both_short_and_long_traces(self):
        self.write(dispatch(1) + SWAP * 3 + FINISH)
        for expected in (2, 4):
            with self.subTest(expected=expected):
                self.driver.reset_mock()
                with self.assertRaisesRegex(ValueError, f"expected {expected} EGL swaps, observed 3"):
                    play_with_format(self.src, expected, last_only=True)
                self.assertEqual(self.driver.eglSwapBuffers.call_count, 3)
                self.driver.glFinish.assert_called_once_with()
                self.assertIsNone(self.ctx.context)

    def test_rejects_readback_only_and_non_swap_output(self):
        self.write(dispatch(1) + recorded_read())
        with self.assertRaisesRegex(ValueError, "requires eglSwapBuffers"):
            play_with_format(self.src, last_only=True)
        # BGRA probe output normally takes precedence over a swap.
        self.write(dispatch(1) + recorded_read(0x80E1) + SWAP)
        with self.assertRaisesRegex(ValueError, "requires EGL swap output"):
            play_with_format(self.src, last_only=True)

    def test_skipped_read_still_checks_gl_and_egl_errors(self):
        self.write(SWAP + dispatch(2) + SWAP)
        self.driver.glGetError.return_value = 0x502
        with self.assertRaisesRegex(ValueError, "replayed GLES call returned error"):
            play_with_format(self.src, 2, last_only=True)
        self.driver.glGetError.return_value = 0
        self.driver.eglSwapBuffers.return_value = False
        with self.assertRaisesRegex(ValueError, "eglSwapBuffers failed"):
            play_with_format(self.src, 2, last_only=True)
        self.driver.glReadPixels.assert_not_called()
