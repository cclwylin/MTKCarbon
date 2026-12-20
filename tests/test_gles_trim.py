"""Exercise the real GLES decoder and trim writer with a one-pixel stand-in for EGL."""

import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bundle import read_parts
from gles_record import DISPLAY, OK, PTR, SURFACE, egl, metadata, pack, setup
from gles_trim import trim


class Pbuffer:
    context = pack_read = None

    def start(self, w, h, version, config):
        self.width, self.height, self.context = w, h, True
        self.bindings = {}

    def close(self):
        self.context = None

    def check(self):
        if not self.context:
            raise AssertionError("GL outside active EGL context")

    def fn(self, name, fmt):
        if name != "glClearColor":
            raise AssertionError(name)
        return self.set_color

    def set_color(self, *rgba):
        self.color = bytes(round(255 * v) for v in rgba)

    def read(self, x=0, y=0, w=None, h=None):
        if x or y or w not in (None, 1) or h not in (None, 1):
            raise AssertionError("read outside single-pixel pbuffer")
        return self.color

    swap = read


SETUP = setup(1, 1, 2, b"".join(pack("II", k, 8) for k in range(0x3021, 0x3025)))
SWAP = egl(20, "QQII", DISPLAY, SURFACE, OK, 1)
READ = pack("7IQQ", 0x0200005C, 0, 0, 1, 1, 0x1908, 0x1401, PTR, 0)
EMPTY = READ + pack("Q", 0)
# A fake swap inside a host result must never be counted as an API call.
HOST = READ + pack("Q", len(SWAP)) + SWAP


def commands(frame, draws=(0, 1, 2)):
    color = pack("I4fQ", 0x02000010, frame / 4, 0, 0, 1, 0)
    # glDrawArrays with count=0 still occupies one draw ordinal.
    return color + b"".join(pack("4IQQ", 0x02000028, 4, i, 0, 0, 0) for i in draws)


def part(calls):
    return metadata() + pack("I", len(calls)) + calls


@patch("gles_play.Context", Pbuffer)
class GLESTrimTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name, "source.pvrcbn")
        self.dst = Path(tmp.name, "out.pvrcbn")
        self.src.write_bytes(part(SETUP + b"".join(commands(i) + HOST + SWAP for i in range(4))))

    def test_frame_range_preserves_prefix_and_strips_pixels(self):
        result = trim(self.src, self.dst, 1, 2)
        self.assertEqual(result["source_frames"], 4)
        self.assertEqual(result["prefix_draws"], 3)
        self.assertEqual(result["draws"], 6)
        expected = [sha256(bytes([i, 0, 0, 255])).hexdigest() for i in (64, 128)]
        self.assertEqual(result["frame_sha256"], expected)
        self.assertEqual(result["source_frame_sha256"], expected)
        want = SETUP + commands(0) + commands(1) + EMPTY + SWAP + commands(2) + EMPTY + SWAP
        self.assertEqual(list(read_parts(self.dst)), [("0.calls.pvrcbn.part", part(want))])

    def test_inclusive_draw_range_resets_at_each_swap(self):
        result = trim(self.src, self.dst, 1, 1, (1, 2))
        self.assertEqual(result["source_draws_in_range"], 3)
        self.assertEqual(result["draws"], 2)
        want = SETUP + commands(0) + commands(1, (1, 2)) + EMPTY + SWAP
        self.assertEqual(next(read_parts(self.dst))[1], part(want))

    def test_invalid_selections_do_not_publish(self):
        for args in [(-1, 1), (0, 4), (1, 0), (0, 2, (0, 0)), (1, 1, (1, 3))]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                trim(self.src, self.dst, *args)
            self.assertFalse(self.dst.exists())

    def test_reject_missing_swap_and_multiple_surfaces(self):
        for calls in [SETUP + commands(0) + HOST, SETUP + commands(0) + SWAP + SETUP]:
            self.src.write_bytes(part(calls))
            with self.assertRaises(ValueError):
                trim(self.src, self.dst, 0, 0)
            self.assertFalse(self.dst.exists())

    def test_output_protection(self):
        self.dst.write_bytes(b"previous")
        with self.assertRaises(FileExistsError):
            trim(self.src, self.dst, 0, 0)
        self.assertEqual(self.dst.read_bytes(), b"previous")
