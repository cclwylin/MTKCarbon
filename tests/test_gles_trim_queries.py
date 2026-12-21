"""Occlusion queries can be read in a later frame of a compact GLES trim."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bundle import read_parts
from gles_record import DISPLAY, OK, PTR, SURFACE, egl, metadata, pack
from gles_trim import FrameIndex, _DRAW, _NORMAL, _SWAP


DRAW = pack("4IQQ", 0x02000028, 4, 0, 3, 0, 0)
SWAP = egl(20, "QQII", DISPLAY, SURFACE, OK, 1)


def begin(name=7, target=0x8C2F):
    return pack("IIIQ", 0x0200008E, target, name, 0)


def end(target=0x8C2F):
    return pack("IIQ", 0x020000A8, target, 0)


def result(name=7, value=1, param=0x8866):
    return pack("IIIQQQI", 0x020000BC, name, param, PTR, 0, 1, value)


class TrimQueries(unittest.TestCase):
    def write(self, prefix, roi, compact=True):
        packets = [*prefix, SWAP, *roi, SWAP]
        index = FrameIndex.__new__(FrameIndex)
        index.attachments, index.checkpoints = {}, {}
        index.boundaries = [len(prefix), len(packets) - 1]
        index.header = metadata()
        # Use nonzero offsets so the reader cannot assume separate packets.
        index.packets = [(b"head" + p + b"tail", 4, len(p) + 4,
                          _DRAW if p == DRAW else _SWAP if p == SWAP else _NORMAL)
                         for p in packets]
        with TemporaryDirectory() as folder:
            path = Path(folder, "candidate.pvrcbn")
            regions = index._write(path, 1, 1, None, compact)[0]
            _, data = next(read_parts(path))
            return data[len(index.header) + 4:], regions.get("empty_occlusion_results", 0)

    def test_delayed_and_repeated_results_then_name_reuse(self):
        before = [begin(), DRAW, end(), result()]
        reuse = [begin(), DRAW, end(), result()]
        available = result(param=0x8867)
        after = [available, result(), *reuse]
        data, changed = self.write(before, after)
        self.assertEqual(changed, 2)
        self.assertEqual(data, begin() + end() + result(value=0) + available +
                         result(value=0) + b"".join(reuse) + SWAP)
        data, changed = self.write(before, after, compact=False)
        self.assertEqual(changed, 0)
        self.assertEqual(data, b"".join(before + after) + SWAP)

    def test_cross_frame_query_with_retained_draw_is_not_empty(self):
        after = [DRAW, end(), result()]
        self.assertEqual(self.write([begin(), DRAW], after),
                         (begin() + b"".join(after) + SWAP, 0))

    def test_unrelated_results_and_deleted_names_are_untouched(self):
        delete = pack("IIQQIQ", 0x0200009F, 1, PTR, 1, 7, 0)
        for prefix, after in (
                ([begin(), DRAW, end()], [result(name=8), result(value=0)]),
                ([begin(), end()], [result()]),
                ([begin(), DRAW, end(), delete], [begin(), end(), result()]),
                ([begin(target=0x8C88), DRAW, end(target=0x8C88)], [result()])):
            with self.subTest(prefix=prefix):
                data, changed = self.write(prefix, after)
                self.assertEqual(changed, 0)
                self.assertEqual(data, b"".join(p for p in prefix if p != DRAW) +
                                 b"".join(after) + SWAP)
