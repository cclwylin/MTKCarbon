"""GLES image boundaries are independent of the whole-case comparison."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gles_coverage import cross, image_spans


def sha(data):
    return hashlib.sha256(data).hexdigest()


class ImageHashTests(unittest.TestCase):
    def simulate(self, pixels, rects, *, typed="", corrupt=None, swap=None):
        def invoke(path, command, env, timeout, log, **kwargs):
            stage = log.removesuffix(".log")
            message = typed if stage == "typed_observer" else ""
            if stage == "pvr_play":
                message = "File loading has finished (0 errors)\n" + typed + "PVRCarbon|Finished\n"
            (path / log).write_text(message)
            if stage in ("pvr_record", "mtk_record"):
                (path / stage.replace("_record", ".pvrcbn")).write_bytes(b"trace")
            if stage == "pvr_record":
                return "0"
            label = {"observed": "reference", "typed_observer": "typed", "mtk_record": "mtk_live"}.get(stage, stage)
            data = bytearray(pixels)
            if label == corrupt:
                data[4] ^= 1
            layout = rects
            if swap and label == "pvr_play":
                data, layout = swap
                (path / "reference.surfaces").write_text("1 3 1 6408\n" * 2)
                (path / "pvr_play.surfaces").write_text("0 3 1 6408\n" * 2)
            (path / (label + ".raw")).write_bytes(data)
            (path / (label + ".rects")).write_text(layout)
            return "0"

        with TemporaryDirectory() as tmp, patch("gles_coverage.setup_job"), \
                patch("gles_coverage.result", return_value=("Pass", "")), \
                patch("gles_coverage.invoke", invoke), \
                patch("gles_coverage.observed", return_value={}), \
                patch("gles_coverage.vendor_ssbo", return_value={}):
            args = SimpleNamespace(work=tmp, suite=Path(tmp), pvr=Path(tmp), egl="", gles="", timeout=1)
            return cross(args, "dEQP-GLES31.functional.image_load_store.test")

    def test_each_normalized_read_has_its_own_digest_in_every_direction(self):
        rects = "0 0 1 1\n0 0 2 1\n0 0 1 1\n"
        raw = b"1111222222223333"
        expected = [sha(b"1111"), sha(b"22222222"), sha(b"3333")]
        row = self.simulate(raw, rects)
        self.assertEqual(row["cross"], "Both")
        self.assertEqual(row["image_sha256"], dict.fromkeys(("reference", "mtk_live", "mtk_play", "pvr_play"), expected))
        for stage in ("mtk_live", "mtk_play", "pvr_play"):
            row = self.simulate(raw, rects, corrupt=stage)
            self.assertNotEqual(row["cross"], "Both")
            self.assertEqual([a == b for a, b in zip(expected, row["image_sha256"][stage])], [True, False, True])

    def test_native_region_hashes_exclude_unread_parts_of_swap(self):
        swap = b"aaaa1111bbbbcccc2222dddd", "0 0 3 1\n" * 2
        row = self.simulate(b"11112222", "1 0 1 1\n" * 2, swap=swap)
        self.assertEqual(row["cross"], "Both")
        self.assertEqual(row["image_sha256"]["pvr_play"], [sha(b"1111"), sha(b"2222")])
        self.assertEqual(row["pvr_play_full_sha256"], sha(swap[0]))

    def test_integer_float_and_mixed_reads_skip_maps_without_losing_offsets(self):
        images = b"i" * 16, b"f" * 32
        for buffer in (b"", b"ssbo"):
            typed = "readback 1404 16 0 0 1 1\n"
            if buffer:
                typed += "readback 90d2 4\n"
            typed += "readback 1406 32 0 0 2 1\n"
            row = self.simulate(images[0] + buffer + images[1], "0 0 1 1\n0 0 2 1\n", typed=typed)
            self.assertEqual(row["cross"], "Both")
            self.assertEqual(row["images"], 0)
            self.assertEqual(len(row["typed_rectangles"]), 2)
            for stage in ("reference", "mtk_live", "mtk_play", "pvr_play"):
                self.assertEqual(row["image_sha256"][stage], [sha(v) for v in images])

    def test_map_only_stream_never_creates_an_image(self):
        row = self.simulate(b"x" * 16, "", typed="readback 90d2 16\n")
        self.assertEqual(row["cross"], "Both")
        self.assertNotIn("image_sha256", row)

    def test_layout_requires_one_valid_rectangle_for_each_typed_image(self):
        rect = (0, 0, 1, 1)
        for tag, size in (("1908", 4), ("1403", 8), ("1404", 16), ("1406", 16), ("8d99", 16)):
            self.assertEqual(image_spans([rect], [(tag, size)]), [(0, size)])
            self.assertIsNone(image_spans([rect], [(tag, size + 1)]))
            self.assertIsNone(image_spans([], [(tag, size)]))
            self.assertIsNone(image_spans([rect, rect], [(tag, size)]))
