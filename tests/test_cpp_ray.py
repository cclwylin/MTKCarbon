"""Helios single-launch C++ generation checks without submitting GPU work."""

import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
from struct import pack
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import benchmark_stream
import cpp_export
import cpp_full
import cpp_ray
import ray_stream
import ray_trim
import solar_cpp
from test_ray_stream import fixture
from writer import metadata


class RayExportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.trace = self.folder / "trim.pvrcbn"
        self.raw = self.folder / "readback.raw"
        self.raw.write_bytes(bytes(range(32)))

    def test_editable_launch_regions_and_extent(self):
        packet = (pack("<Q", 12) + pack("<4Q", 1, 0x5000, 32, 32) * 3
                  + pack("<4Q", 1, 0, 0, 0) + pack("<3I", 1920, 1080, 1))
        text = cpp_ray.dispatch(packet)
        self.assertEqual(text.count("{0x5000ULL, 32ULL, 32ULL}"), 3)
        self.assertIn("handle<VkCommandBuffer>(s, 0xcULL), tables, 1920, 1080, 1", text)
        self.assertIsNone(cpp_ray.dispatch(packet[:-4]))
        self.assertIsNone(cpp_ray.dispatch(packet[:8] + bytes(8) + packet[16:]))

    def write(self, records):
        data = b"".join(records)
        self.trace.write_bytes(metadata(queue_wait_frames=True) + pack("<I", len(data)) + data)

    @patch.object(ray_stream, "_prefix", side_effect=lambda code: ([], 0))
    def test_sparse_keeps_tlas_updates_and_unselected_waits(self, _):
        setup, first, second, end = fixture()
        full = setup + first + second + second + end
        self.write(full)
        stream = ray_stream.Stream(self.trace)
        self.assertFalse(solar_cpp.known_shaders(stream))
        shader = stream.names.index("vkCreateShaderModule")
        bits = hashlib.sha256(stream.packet(shader)[60:-28]).hexdigest()
        with patch.object(solar_cpp, "HELIOS_SHADERS", (bits,)):
            self.assertTrue(solar_cpp.known_shaders(stream))
        header = bytes(range(20))
        prefix = header + b"".join(full)
        launch = stream.names.index("vkCmdTraceRaysKHR", stream.bounds[1])
        reduced = solar_cpp.sparse_commands(stream, prefix, 2, 2)
        self.assertEqual(reduced, header + b"".join(full[:launch] + full[launch + 1:]))
        with self.assertRaisesRegex(ValueError, "exact offset"):
            solar_cpp.sparse_commands(stream, prefix[1:], 2, 2)

    @patch.object(ray_stream, "_prefix", side_effect=lambda code: ([], 0))
    def test_roi_keeps_complete_tlas_update_without_sidecar(self, _):
        setup, first, second, end = fixture()
        for prefix, frame in ((setup, first), (setup + [first[-3]], second)):
            self.write(prefix + frame + end)
            stream = ray_stream.Stream(self.trace, allow_single=True)
            rows = cpp_ray._validated_rows(stream)
            labels = {str(code): name for (_, code), name in zip(rows, stream.names, strict=True)}
            self.assertEqual(cpp_full._ranges(self.trace, rows, labels, False, True),
                             (len(prefix), len(prefix) + len(frame)))
        # A trace digest alone does not prevent editing the sidecar to move
        # the first command of the TLAS update into initialization.
        lo, hi = len(prefix) + 1, len(prefix) + len(frame)
        regions = dict(init=dict(last_uid=lo), teardown=dict(first_uid=hi + 1, last_uid=len(rows)),
                       frame_roi=dict(first_uid=lo + 1, last_uid=hi, record_count=hi - lo))
        meta = dict(schema_version=1, regions=regions, output=dict(sha256=cpp_ray._digest(self.trace)))
        self.trace.with_suffix(".json").write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, "complete frame region"):
            cpp_full._ranges(self.trace, rows, labels, False, True)

    def test_repeat_checks_each_plane_and_exact_length(self):
        value = self.raw.read_bytes()
        result = self.folder / "frame.bin"
        result.write_bytes(value * 2)
        self.assertEqual(solar_cpp.compare_repeats(self.raw, result, 2), [cpp_ray._digest(self.raw)] * 2)
        for length in (63, 65):
            result.write_bytes((value * 3)[:length])
            with self.assertRaises(ValueError):
                solar_cpp.compare_repeats(self.raw, result, 2)
        for index in (15, 31, 47, 63):
            data = bytearray(value * 2)
            data[index] ^= 1
            result.write_bytes(data)
            with self.assertRaisesRegex(ValueError, f"repetition {index // 32 + 1}"):
                solar_cpp.compare_repeats(self.raw, result, 2)

    @unittest.skipUnless(find_spec("numpy") and find_spec("PIL") and shutil.which("c++"),
                         "NumPy, Pillow and C++ required")
    def test_png_layers_rounding_nonfinite_and_exact_raw(self):
        from PIL import Image

        # Compile the actual generated main against two synthetic 1x2 planes.
        # 0.7f * 255 rounds down in double precision but up as a float.
        data = pack("<16f", -1, 0.5, 2, 1, 0.7, 1, 0, -0.5,
                    float("inf"), float("nan"), 0.25, 0.75, 1, 1, 1, 0.5)
        self.raw.write_bytes(data)
        result = self.folder / "cpp.bin"
        cpp_export.build_files(self.folder, dict(profile="helios", format="RGBA32F",
                                                width=1, height=2, bytes=len(data), output=result.name))
        (self.folder / "project.hpp").write_text("""
#include <fstream>
#include <iostream>
void init() {}
void roi() { std::cout << std::ifstream("readback.raw", std::ios::binary).rdbuf(); }
void teardown() {}
""")
        subprocess.run(["c++", "-std=c++17", "main.cpp", "-lz", "-o", "sample"], cwd=self.folder, check=True)
        with result.open("wb") as output:
            subprocess.run(["./sample", "--repeat", "2"], cwd=self.folder, stdout=output, check=True)
        folder = self.folder / "png"
        expected = [(0, 128, 255, 255, 178, 255, 0, 0), (0, 0, 64, 191, 255, 255, 255, 128)]
        digest, views = solar_cpp.compare_frames(self.raw, result, 2, folder, width=1, height=2)
        self.assertEqual(digest, [cpp_ray._digest(self.raw)] * 2)
        for layer, rgba in enumerate(expected):
            with Image.open(folder / f"native_layer{layer}.png") as image:
                self.assertEqual(image.tobytes(), bytes(rgba))
            self.assertEqual(views[layer]["differing_pixels"], [0, 0])
        (self.folder / "frame_0001_layer1.png").unlink()
        with self.assertRaisesRegex(ValueError, "missing or extra"):
            solar_cpp.compare_frames(self.raw, result, 2, self.folder / "missing", width=1, height=2)
        # Equal raw frames cannot excuse a bad second PNG.
        altered = bytes([0, 0, 64, 190, 255, 255, 255, 128])
        Image.frombytes("RGBA", (1, 2), altered).save(self.folder / "frame_0001_layer1.png")
        with self.assertRaisesRegex(ValueError, "layer 1 PNG differs at repetition 2"):
            solar_cpp.compare_frames(self.raw, result, 2, self.folder / "bad", width=1, height=2)
        # Conversely a change invisible after clamping is still a raw failure.
        result.write_bytes(data + pack("<f", -2) + data[4:])
        with self.assertRaisesRegex(ValueError, "output differs at repetition 2"):
            solar_cpp.compare_frames(self.raw, result, 2, self.folder / "bad-raw", width=1, height=2)

    @patch.object(ray_stream, "_prefix", side_effect=lambda code: ([], 0))
    def test_reject_multi_or_accumulated_launch(self, _):
        for start, error in ((0, cpp_full.NeedsTrim), (1, ValueError)):
            setup, first, second, end = fixture(start)
            self.write(setup + first + second + end)
            with self.assertRaises(error):
                cpp_ray.export(self.trace, self.folder, 30)

    @patch.object(ray_stream, "_prefix", side_effect=lambda code: ([], 0))
    @patch.object(benchmark_stream, "HELIOS_HD_BYTES", 32)
    @patch.object(ray_trim, "_SIZE", 32)
    def test_packet_offsets_and_validation(self, _):
        setup, first, _, end = fixture()
        records = setup + first + end
        self.write(records)
        md = ray_trim.readback(self.raw)
        self.assertEqual([p["sha256"] for p in md["planes"]],
                         [hashlib.sha256(bytes(range(i, i + 16))).hexdigest() for i in (0, 16)])
        info = dict(name=self.trace.name, sha256=cpp_ray._digest(self.trace), readback=md)
        self.trace.with_suffix(".json").write_text(json.dumps(dict(output=info)))
        with patch.object(cpp_full, "export", return_value={}) as emit:
            cpp_ray.export(self.trace, self.folder, 30)
            self.assertIsNone(emit.call_args.kwargs["prevalidated"])
            cpp_ray.export(self.trace, self.folder, 30, reference=self.raw)
            rows, raw = emit.call_args.kwargs["prevalidated"]
            self.assertEqual(raw, self.raw)
            pos = 20
            self.assertEqual(len(records), len(rows))
            for packet, (offset, code) in zip(records, rows, strict=True):
                self.assertEqual((offset, code), (pos, int.from_bytes(packet[:4], "little")))
                pos += len(packet)
            self.raw.write_bytes(bytes(32))
            with self.assertRaisesRegex(ValueError, "disagree"):
                cpp_ray.export(self.trace, self.folder, 30, reference=self.raw)
