"""The editable compact Vulkan projects must run without a trace or player."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import bundle
import cpp_compact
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
    ])


class CompactSourceTests(unittest.TestCase):
    def test_editable_fields_in_all_examples(self):
        for name, (profile, snippet) in PROFILES.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                info = cpp_compact.export(EXAMPLES / f"{name}.pvrcbn", profile, out)
                src = (out / "main.cpp").read_text()
                self.assertIn(snippet, src)
                self.assertNotIn("std::cin", src)
                self.assertNotIn(".pvrcbn", src)
                self.assertGreater(info["bytes"], 0)
                if profile in ("compute", "triangle", "renderheadless"):
                    self.assertTrue((out / "SaschaWillems-LICENSE.md").exists())
                    modules = sorted(out.glob("*.inc"))
                    self.assertEqual(len(modules), 1 if profile == "compute" else 2)
                    for shader in modules:
                        self.assertIn("0x07230203u", shader.read_text())
                        self.assertIn(f'#include "{shader.name}"', src)

    def test_transfer_uploads_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            trace = out / "mixed.pvrcbn"
            transfer_trace(trace)
            meta = cpp_compact.export(trace, "transfer", out)
            self.assertEqual(meta["buffer_sizes"], [12, 12])
            self.assertEqual(meta["bytes"], 24)
            self.assertEqual((out / "uploads.bin").read_bytes(), b"ABCDEWXYZ")
            src = (out / "main.cpp").read_text()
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
    def build_and_run(self, out):
        subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "main.cpp", "-lvulkan", "-o", "replay"],
                       cwd=out, check=True, timeout=120)
        return subprocess.check_output(["./replay"], cwd=out, stdin=subprocess.DEVNULL, timeout=30)

    def test_all_examples_and_edited_draw(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, (profile, _) in PROFILES.items():
                with self.subTest(name=name):
                    out = root / name
                    out.mkdir()
                    trace = EXAMPLES / f"{name}.pvrcbn"
                    meta = cpp_compact.export(trace, profile, out)
                    expected = root / f"{name}.bin"
                    subprocess.run([ROOT / "MTKCarbon", "play", trace, "--profile", profile, "-o", expected],
                                   stdout=subprocess.DEVNULL, check=True, timeout=60)
                    self.assertEqual(meta["bytes"], expected.stat().st_size)
                    self.assertEqual(self.build_and_run(out), expected.read_bytes())
            out = root / "triangle"
            src = out / "main.cpp"
            src.write_text(src.read_text().replace("f.counts = {3};", "f.counts = {0};"))
            self.assertEqual(self.build_and_run(out), (root / "no_draw.bin").read_bytes())

    def test_mixed_transfer_without_source_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            trace = out / "trace.pvrcbn"
            transfer_trace(trace)
            cpp_compact.export(trace, "transfer", out)
            trace.unlink()
            self.assertEqual(self.build_and_run(out), b"ABCDE\0\0\0WXYZ" * 2)
