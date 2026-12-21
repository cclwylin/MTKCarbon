"""Independent observer checks for GLES3 buffer read maps."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from gles_coverage import buffer_map_reads, buffer_map_sequence, buffer_read_map, cross, cross_environment, typed_layout


PREFIX = "dEQP-GLES3.functional.buffer.map.read.sub_data."
READ_WRITE = "dEQP-GLES3.functional.buffer.map.read_write.map_read."
LOG = "mapped 88eb 17 501 1\nreadback 88eb 501\n"


class BufferReadTests(unittest.TestCase):
    def test_read_write_checks_full_store_before_and_after_update(self):
        for target, tag in (
            ("array", "8892"), ("element_array", "8893"), ("pixel_pack", "88eb"),
            ("pixel_unpack", "88ec"), ("copy_read", "8f36"), ("copy_write", "8f37"),
            ("uniform", "8a11"), ("transform_feedback", "8c8e"),
        ):
            read = (tag, "0", "1019", "1")
            for extent, start, size in (("full", "0", "1019"), ("partial", "17", "501")):
                name = READ_WRITE + target + "_" + extent
                with self.subTest(name=name):
                    env = cross_environment(name)
                    self.assertEqual(env["MTK_GLES_BUFFER_READ"], "1")
                    self.assertEqual(env["MTK_GLES_BUFFER_USAGE"], str(0x88E4))
                    self.assertEqual(env["MTK_GLES_BUFFER_UPLOAD"],
                                     "map_read_write" if extent == "full" else "map_read_write_partial")
                    self.assertEqual(buffer_read_map(name), read)
                    self.assertEqual(buffer_map_sequence(name), [read, (tag, start, size, "3"), read])
                    self.assertEqual(buffer_map_reads(name), [(tag, 1019), (tag, 1019)])
        for name in (READ_WRITE + "array_full.more", READ_WRITE + "unknown_full",
                     READ_WRITE.replace("map_read", "render_as_vertex_array") + "array_partial",
                     READ_WRITE.replace("map_read", "render_as_index_array") + "array_full",
                     READ_WRITE.replace("map_read", "usage_hints") + "array_static_draw"):
            self.assertEqual(buffer_map_reads(name), [])
            self.assertNotIn("MTK_GLES_BUFFER_READ", cross_environment(name))

    def test_map_write_extent_only_changes_upload_not_final_read(self):
        prefix = "dEQP-GLES3.functional.buffer.map.write.map_read."
        for target, tag in (
            ("array", "8892"), ("element_array", "8893"), ("pixel_pack", "88eb"),
            ("pixel_unpack", "88ec"), ("copy_read", "8f36"), ("copy_write", "8f37"),
            ("uniform", "8a11"), ("transform_feedback", "8c8e"),
        ):
            for extent, start, size in (("full", "0", "1019"), ("partial", "17", "501")):
                name = prefix + target + "_" + extent
                with self.subTest(name=name):
                    env = cross_environment(name)
                    self.assertEqual(env["MTK_GLES_BUFFER_READ"], "1")
                    self.assertEqual(env["MTK_GLES_BUFFER_USAGE"], str(0x88E4))
                    self.assertEqual(env["MTK_GLES_BUFFER_UPLOAD"],
                                     "map_write" if extent == "full" else "map_write_partial")
                    self.assertEqual(buffer_map_sequence(name),
                                     [(tag, start, size, "2"), (tag, "0", "1019", "1")])
        for name in (prefix + "array_partial.extra", prefix + "unknown_full",
                     prefix.replace("write.map_read", "read.map_read") + "array_full",
                     prefix.replace("map_read", "render_as_index_array") + "array_partial",
                     prefix.replace("map_read", "render_as_vertex_array") + "array_full"):
            self.assertIsNone(buffer_read_map(name))
            self.assertNotIn("MTK_GLES_BUFFER_READ", cross_environment(name))

    def test_only_cts_read_maps_opt_in(self):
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
                    mapped = name.replace("sub_data", "map_write")
                    self.assertEqual(buffer_map_sequence(mapped), [(tag, "0", "1019", "2"),
                                                                   (tag, start, size, "1")])
                    self.assertEqual(cross_environment(mapped)["MTK_GLES_BUFFER_UPLOAD"], "map_write")
            for frequency, base in (("stream", 0x88E0), ("static", 0x88E4), ("dynamic", 0x88E8)):
                for i, direction in enumerate(("draw", "read", "copy")):
                    name = PREFIX.replace("sub_data", "usage_hints") + f"{target}_{frequency}_{direction}"
                    self.assertEqual(buffer_map_sequence(name), [(tag, "0", "1019", "1")])
                    self.assertEqual(cross_environment(name)["MTK_GLES_BUFFER_USAGE"], str(base + i))
        for name in (PREFIX + "array_bad", PREFIX + "bad_full", PREFIX + "array_full.more",
                     PREFIX.replace("sub_data", "usage_hints") + "array_bad_read",
                     PREFIX.replace("sub_data", "map_write") + "array_partial.more",
                     PREFIX.replace(".read.", ".write.") + "array_full",
                     PREFIX.replace("GLES3.", "GLES31.") + "array_full"):
            self.assertIsNone(buffer_read_map(name))
            self.assertNotIn("MTK_GLES_BUFFER_READ", cross_environment(name))

    def probe(self, *, native=LOG, vendor=LOG, corrupt=None, method="sub_data", corrupt_index=-1):
        def invoke(path, command, env, timeout, log, **kwargs):
            if method != "texture":
                self.assertEqual(env["MTK_GLES_BUFFER_READ"], "1")
            stage = log.removesuffix(".log")
            message = ""
            if stage in ("typed_observer", "pvr_play"):
                if method != "texture":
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
                payload = bytearray(b"a" * 1019 + b"b" * 1019 if method == "read_write" else b"x" * 501)
                if stem == corrupt:
                    payload[corrupt_index] ^= 1
                (path / (stem + ".raw")).write_bytes(payload)
            return "0"

        with TemporaryDirectory() as tmp, patch("gles_coverage.setup_job"), \
                patch("gles_coverage.result", return_value=("Pass", "")), \
                patch("gles_coverage.invoke", invoke), \
                patch("gles_coverage.observed", lambda path, env, name: env.copy()), \
                patch("gles_coverage.vendor_ssbo", lambda path, env: env.copy()):
            args = SimpleNamespace(work=tmp, suite=Path(tmp), pvr=Path(tmp), egl="", gles="", timeout=1)
            if method == "texture":
                return cross(args, "dEQP-GLES31.functional.image_load_store.buffer.store.rgba32f")
            prefix = READ_WRITE if method == "read_write" else PREFIX.replace("sub_data", method)
            return cross(args, prefix + "pixel_pack_partial")

    def test_texture_map_requires_live_bytes_and_matching_layout(self):
        valid = "mapped 8c2a 0 501 1\nreadback 8c2a 501\n"
        row = self.probe(native=valid, vendor=valid, method="texture")
        self.assertEqual(row["cross"], "Both")
        self.assertEqual(row["texture_buffer_bytes"], 501)
        self.assertEqual(row["native_maps"], row["pvr_play_maps"])
        for wrong in (valid.splitlines()[1], valid.replace("501 1", "501 3"),
                      valid.replace("501 1", "502 1"), valid + valid):
            self.assertNotIn("reads", self.probe(native=wrong, vendor=valid, method="texture"))
            self.assertNotEqual(self.probe(native=valid, vendor=wrong, method="texture")["cross"], "Both")
        for wrong in (valid.replace(" 0 ", " 1 "), valid.replace("8c2a", "90d2")):
            self.assertNotEqual(self.probe(native=valid, vendor=wrong, method="texture")["cross"], "Both")
        for stage in ("typed", "mtk_live", "mtk_play", "pvr_play"):
            self.assertNotEqual(self.probe(native=valid, vendor=valid, method="texture",
                                           corrupt=stage)["cross"], "Both")

    def test_read_write_requires_both_reads_and_exact_middle_mapping(self):
        read = "mapped 88eb 0 1019 1\nreadback 88eb 1019\n"
        update = "mapped 88eb 17 501 3\n"
        valid = read + update + read
        row = self.probe(native=valid, vendor=valid, method="read_write")
        self.assertEqual(row["cross"], "Both")
        self.assertEqual(row["reads"], [("88eb", 1019), ("88eb", 1019)])
        for wrong in (read + update, update + read, read + read + update, read + read,
                      valid.replace("501 3", "501 2"), valid.replace("17 501", "0 1019"),
                      valid.replace("17 501", "18 501"), valid + "readback 88eb 501\n"):
            self.assertEqual(self.probe(native=wrong, vendor=valid, method="read_write")["cross"], "NotVerified")
            self.assertNotEqual(self.probe(native=valid, vendor=wrong, method="read_write")["cross"], "Both")
        for stage in ("reference", "typed", "mtk_live", "mtk_play", "pvr_play"):
            for index in (0, 1019, 2037):
                self.assertNotEqual(self.probe(native=valid, vendor=valid, method="read_write",
                                               corrupt=stage, corrupt_index=index)["cross"], "Both")

    def test_mapped_upload_precedes_read_and_does_not_create_an_extra_output(self):
        write = "mapped 88eb 0 1019 2\n"
        valid = write + LOG
        row = self.probe(native=valid, vendor=valid, method="map_write")
        self.assertEqual(row["cross"], "Both")
        self.assertEqual(row["reads"], [("88eb", 501)])
        for wrong in (LOG, LOG + write, write + valid, valid.replace("1019", "1018"),
                      valid.replace("1019 2", "1019 1"), valid + "readback 88eb 1019\n"):
            self.assertEqual(self.probe(native=wrong, vendor=valid, method="map_write")["cross"], "NotVerified")
            self.assertNotEqual(self.probe(native=valid, vendor=wrong, method="map_write")["cross"], "Both")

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
