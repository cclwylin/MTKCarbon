"""Independent observer checks for GLES3 buffer sub-data read maps."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from gles_coverage import buffer_read_map, cross, cross_environment, typed_layout


PREFIX = "dEQP-GLES3.functional.buffer.map.read.sub_data."
LOG = "mapped 88eb 17 501 1\nreadback 88eb 501\n"


class BufferReadTests(unittest.TestCase):
    def test_only_cts_sub_data_read_maps_opt_in(self):
        for target, tag in (
            ("array", "8892"), ("element_array", "8893"), ("pixel_pack", "88eb"),
            ("pixel_unpack", "88ec"), ("copy_read", "8f36"), ("copy_write", "8f37"),
            ("uniform", "8a11"), ("transform_feedback", "8c8e"),
        ):
            for extent, start, size in (("full", "0", "1019"), ("partial", "17", "501")):
                name = PREFIX + target + "_" + extent
                with self.subTest(case=name):
                    self.assertEqual(buffer_read_map(name), (tag, start, size, "1"))
                    self.assertEqual(cross_environment(name)["MTK_GLES_BUFFER_READ"], "1")
                    self.assertEqual(typed_layout(f"readback {tag} {size}"), ([(tag, int(size))], []))
        for name in (PREFIX + "array_bad", PREFIX + "bad_full", PREFIX + "array_full.more",
                     PREFIX.replace(".read.", ".write.") + "array_full",
                     PREFIX.replace("GLES3.", "GLES31.") + "array_full"):
            self.assertIsNone(buffer_read_map(name))
            self.assertNotIn("MTK_GLES_BUFFER_READ", cross_environment(name))

    def probe(self, *, native=LOG, vendor=LOG, corrupt=None):
        def invoke(path, command, env, timeout, log, **kwargs):
            self.assertEqual(env["MTK_GLES_BUFFER_READ"], "1")
            stage = log.removesuffix(".log")
            message = ""
            if stage in ("typed_observer", "pvr_play"):
                self.assertEqual(env["WATCH_BUFFER_READ"], "1")
                message = native if stage == "typed_observer" else (
                    "File loading has finished (0 errors)\n" + vendor + "PVRCarbon|Finished\n"
                )
            (path / log).write_text(message)
            if stage in ("pvr_record", "mtk_record"):
                (path / stage.replace("_record", ".pvrcbn")).write_bytes(b"trace")
            if stage != "pvr_record":
                stem = {"observed": "reference", "typed_observer": "typed",
                        "mtk_record": "mtk_live"}.get(stage, stage)
                payload = b"x" * 500 + (b"y" if stem == corrupt else b"x")
                (path / (stem + ".raw")).write_bytes(payload)
            return "0"

        with TemporaryDirectory() as tmp, patch("gles_coverage.setup_job"), \
                patch("gles_coverage.result", return_value=("Pass", "")), \
                patch("gles_coverage.invoke", invoke), \
                patch("gles_coverage.observed", lambda path, env, name: env.copy()), \
                patch("gles_coverage.vendor_ssbo", lambda path, env: env.copy()):
            args = SimpleNamespace(work=tmp, suite=Path(tmp), pvr=Path(tmp), egl="", gles="", timeout=1)
            return cross(args, PREFIX + "pixel_pack_partial")

    def test_matching_bytes_require_a_single_correct_read_map(self):
        self.assertEqual(self.probe()["cross"], "Both")
        for log in ("", LOG + LOG, LOG.replace("17", "0"), LOG.replace("88eb", "8892"),
                    LOG.replace("501 1", "501 3"), LOG.replace("88eb 501", "88eb 500")):
            with self.subTest(log=log):
                self.assertNotIn("reads", self.probe(native=log))
                self.assertNotEqual(self.probe(vendor=log)["mtk_to_pvr"], "Match")

    def test_correct_metadata_cannot_mask_corrupt_bytes(self):
        for stage in ("reference", "typed", "mtk_live", "mtk_play", "pvr_play"):
            with self.subTest(stage=stage):
                self.assertNotEqual(self.probe(corrupt=stage)["cross"], "Both")


if __name__ == "__main__":
    unittest.main()
