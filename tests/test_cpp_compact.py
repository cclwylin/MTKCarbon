"""The editable compact Vulkan projects must run without a trace or player."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import bundle
import cpp_compact
import cpp_export
import writer


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PROFILES = {
    "fill": ("transfer", "vkCmdFillBuffer("),
    "clear": ("clear", "vkCmdClearColorImage("),
    "triangle": ("triangle", "f.counts = {3};"),
    "no_draw": ("triangle", "f.counts = {0};"),
    "renderheadless": ("renderheadless", "f.counts = {3, 3, 3};"),
    "computeheadless": ("compute", "cmd.dispatch(w.x, w.y, w.z);"),
}


def transfer_trace(path):
    writer.write(path, {1: 12, 2: 12}, [
        [("host", 1, 0, 5, b"ABCDE"), ("update", 1, 8, 4, b"WXYZ")],
        [("copy", 1, 2, 0, 0, 12)],
        # Poison the first buffer's partial host write for the next frame.
        [("fill", 1, 4, 4, 0xffffffff)],
    ])


class CompactSourceTests(unittest.TestCase):
    def test_editable_fields_in_all_examples(self):
        for name, (profile, snippet) in PROFILES.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                info = cpp_compact.export(EXAMPLES / f"{name}.pvrcbn", profile, out)
                init = (out / "init.cpp").read_text()
                roi = (out / "roi.cpp").read_text()
                self.assertIn("void init()", init)
                self.assertIn("void teardown()", init)
                self.assertIn("void roi()", roi)
                self.assertIn(snippet, roi)
                self.assertNotIn("state.emplace()", roi)
                self.assertNotIn("createDeviceUnique", roi)
                src = init + roi + (out / "state.hpp").read_text()
                self.assertNotIn("std::cin", src)
                self.assertNotIn(".pvrcbn", src)
                self.assertGreater(info["bytes"], 0)
                if profile in ("compute", "triangle", "renderheadless"):
                    self.assertTrue((out / "SaschaWillems-LICENSE.md").exists())
                    modules = sorted(out.glob("*.inc"))
                    self.assertEqual(len(modules), 1 if profile == "compute" else 2)
                    for shader in modules:
                        self.assertIn("0x07230203u", shader.read_text())
                        self.assertIn(f'#include "{shader.name}"', init)

    def test_transfer_uploads_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            trace = out / "mixed.pvrcbn"
            transfer_trace(trace)
            meta = cpp_compact.export(trace, "transfer", out)
            self.assertEqual(meta["buffer_sizes"], [12, 12])
            self.assertEqual(meta["bytes"], 24)
            self.assertEqual((out / "uploads.bin").read_bytes(), b"ABCDEWXYZ")
            src = (out / "roi.cpp").read_text()
            self.assertLess(src.index("gpu.hostWrite("), src.index("vkCmdUpdateBuffer("))
            self.assertLess(src.index("vkCmdUpdateBuffer("), src.index("vkCmdCopyBuffer("))

    def test_reject_unverified_shader_before_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            trace = out / "tampered.part"
            data = bytearray(next(bundle.read_parts(EXAMPLES / "triangle.pvrcbn"))[1])
            data[data.index(bytes.fromhex("03022307")) + 24] ^= 1
            trace.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "GLSL modules"):
                cpp_compact.export(trace, "triangle", out)
            self.assertEqual(list(out.iterdir()), [trace])


@unittest.skipUnless(os.getenv("MTK_CPP_TEST") == "1", "set MTK_CPP_TEST=1 to build all standalone projects")
class CompactRunTests(unittest.TestCase):
    def prepare(self, trace, profile, out):
        meta = cpp_compact.export(trace, profile, out)
        meta.update(profile=profile, output="frame.rgba" if meta["format"] == "RGBA8" else "frame.bin")
        cpp_export.build_files(out, meta)
        return meta

    def check_frames(self, out, expected, meta):
        from PIL import Image

        self.assertEqual(len(expected), meta["bytes"])
        subprocess.run(["make", "-s", "all"], cwd=out, check=True, timeout=180)
        for args, count in (([], 1), (["--repeat", "3"], 3)):
            result = subprocess.check_output(["./replay", *args], cwd=out, stdin=subprocess.DEVNULL, timeout=30)
            self.assertEqual(len(result), count * len(expected))
            for i in range(count):
                self.assertEqual(result[i * len(expected):(i + 1) * len(expected)], expected)
            images = [out / f"frame_{i:04d}.png" for i in range(count)] if meta["format"] == "RGBA8" else []
            self.assertEqual(sorted(out.glob("*.png")), images)
            for path in images:
                with Image.open(path) as image:
                    self.assertEqual((image.format, image.mode), ("PNG", "RGBA"))
                    self.assertEqual(image.size, (meta["width"], meta["height"]))
                    self.assertEqual(image.tobytes(), expected)
                path.unlink()

    def test_all_examples_and_edited_draw(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata = {}
            for name, (profile, _) in PROFILES.items():
                with self.subTest(name=name):
                    out = root / name
                    out.mkdir()
                    trace = EXAMPLES / f"{name}.pvrcbn"
                    metadata[name] = self.prepare(trace, profile, out)
                    expected = root / f"{name}.bin"
                    subprocess.run([ROOT / "MTKCarbon", "play", trace, "--profile", profile, "-o", expected],
                                   stdout=subprocess.DEVNULL, check=True, timeout=60)
                    self.check_frames(out, expected.read_bytes(), metadata[name])
            out = root / "triangle"
            src = out / "roi.cpp"
            src.write_text(src.read_text().replace("f.counts = {3};", "f.counts = {0};"))
            self.check_frames(out, (root / "no_draw.bin").read_bytes(), metadata["triangle"])

    def test_mixed_transfer_without_source_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            trace = out / "trace.pvrcbn"
            transfer_trace(trace)
            meta = self.prepare(trace, "transfer", out)
            trace.unlink()
            self.check_frames(out, b"ABCD" + b"\xff" * 4 + b"WXYZ" + b"ABCDE\0\0\0WXYZ", meta)
