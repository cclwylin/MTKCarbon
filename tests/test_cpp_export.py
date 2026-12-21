"""Single-frame publication and precise Vulkan argument extraction."""

import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

import cpp_export
import cpp_full

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "MTKCarbon"
SAMPLES = ROOT / "examples"


class ExportTests(unittest.TestCase):
    def test_auto_profiles(self):
        for sample, profile in (("clear", "clear"), ("fill", "transfer"), ("triangle", "triangle"),
                                ("no_draw", "triangle"), ("computeheadless", "compute"),
                                ("renderheadless", "renderheadless")):
            self.assertEqual(cpp_export.detect(SAMPLES / (sample + ".pvrcbn")), profile)

    def test_source_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "frame with spaces"
            result = subprocess.check_output([CLI, "cpp", SAMPLES / "triangle.pvrcbn", "--frame", "0", "-o", out])
            meta = json.loads((out / "frame.json").read_text())
            self.assertEqual(json.loads(result), dict(meta, directory=str(out)))
            self.assertIs(meta["verified"], False)
            self.assertFalse((out / "replay").exists())
            self.assertIn("f.counts = {3}", (out / "main.cpp").read_text())
            self.assertNotIn(str(ROOT), (out / "Makefile").read_text())

    def test_never_overwrite_or_publish_partial_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = root / "existing"
            existing.mkdir()
            (existing / "keep").write_text("unchanged")
            link = root / "link"
            link.symlink_to(root / "missing")
            bad = root / "bad"
            bad.write_bytes(b"PK")
            for trace, out, flags in [
                (SAMPLES / "triangle.pvrcbn", existing, []),
                (SAMPLES / "triangle.pvrcbn", link, []),
                (bad, root / "invalid", []),
                (SAMPLES / "triangle.pvrcbn", root / "build", ["--verify"]),
            ]:
                with self.subTest(out=out):
                    proc = subprocess.run([CLI, "export-cpp", trace, "-o", out, *flags],
                                          env=dict(os.environ, CXX="false"), capture_output=True)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertNotIn(b"Traceback", proc.stderr)
            self.assertEqual(set(root.iterdir()), {existing, link, bad})
            self.assertTrue(link.is_symlink())
            self.assertEqual((existing / "keep").read_text(), "unchanged")

    def test_exact_command_boundaries_and_summary(self):
        code = bytes(20) + struct.pack("<III", 1, 2, 3)
        log = [b"0 @20 00000001", b"1 @28 00000003", b"MTKCarbon: replayed 2 records, 1 presents"]
        self.assertEqual(cpp_full._index(log, code), [(20, 1), (28, 3)])
        for line in (b"1 @20 00000001", b"1 @28 00000002", b"1 @32 00000003", b"2 @28 00000003"):
            with self.assertRaises(ValueError):
                cpp_full._index([log[0], line, log[-1]], code)
        for incomplete in (log[:-1], log[::2], []):
            with self.assertRaises(ValueError):
                cpp_full._index(incomplete, code)

    def test_offscreen_requires_zero_presents(self):
        code = bytes(20) + struct.pack("<I", 1)
        log = [b"0 @20 00000001", b"MTKCarbon: replayed 1 records, 0 presents"]
        with self.assertRaisesRegex(ValueError, "presentation count"):
            cpp_full._index(log, code)
        self.assertEqual(cpp_full._index(log, code, 0), [(20, 1)])

    def test_explicit_push_constants_keep_address_relocation(self):
        payload = struct.pack("<QQIIIQQII", 1, 2, 4, 0, 8, 3, 8, 0x11223344, 0)
        code = cpp_full._simple("vkCmdPushConstants", payload)
        self.assertIn("0x11223344u", code)
        self.assertLess(code.index("patchAddresses("), code.index("vkCmdPushConstants("))
        self.assertIsNone(cpp_full._simple("vkCmdPushConstants", payload[:-4]))

    def test_draw_and_signed_offset_are_explicit(self):
        payload = struct.pack("<QIIIiI", 80, 3, 1, 0, -2, 0)
        code = bytes(20) + struct.pack("<I", 1) + payload + struct.pack("<IQ", 2, 80)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            info = cpp_full._emit(out, code, [(20, 1), (52, 2)],
                                  {"1": "vkCmdDrawIndexed", "2": "vkEndCommandBuffer"})
            self.assertEqual(info["draws"], 1)
            source = (out / "main.cpp").read_text()
            self.assertIn("vkCmdDrawIndexed(handle<VkCommandBuffer>(s, 0x50ULL), 3, 1, 0, -2, 0)", source)
            self.assertIn("captured::vkEndCommandBuffer(parameters(s, 20))", source)
            self.assertEqual((out / "parameters.bin").read_bytes(), bytes(20) + struct.pack("<Q", 80))


@unittest.skipUnless(os.getenv("MTK_CPP_FULL_TRACE"), "set MTK_CPP_FULL_TRACE to a Sascha triangle capture")
class VulkanRunTests(unittest.TestCase):
    def test_rebuild_edited_triangle_without_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = root / "source.pvrcbn"
            shutil.copyfile(os.environ["MTK_CPP_FULL_TRACE"], trace)
            out = root / "frame"
            result = subprocess.check_output([CLI, "export-cpp", trace, "-o", out, "--frame", "0", "--verify"])
            trace.unlink()
            meta = json.loads(result)
            self.assertTrue(meta["verified"])
            self.assertEqual((meta["profile"], meta["draws"], meta["shaders"]), ("full", 1, 2))
            frame = out / "frame.rgba"
            original = frame.read_bytes()
            source = out / "main.cpp"
            code, edits = re.subn(r"(vkCmdDrawIndexed\(handle<[^\n]+?\), )3,", r"\g<1>0,", source.read_text())
            self.assertEqual(edits, 1)
            source.write_text(code)
            subprocess.run(["make", "-s", "run"], cwd=out, check=True)
            edited = frame.read_bytes()
            self.assertNotEqual(original, edited)
            self.assertEqual(edited, edited[:4] * (meta["width"] * meta["height"]))


@unittest.skipUnless(os.getenv("MTK_CPP_HEADLESS_TRACE"), "set MTK_CPP_HEADLESS_TRACE to a full MTK renderheadless capture")
class LinearImageTests(unittest.TestCase):
    def test_mtk_linear_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = os.environ["MTK_CPP_HEADLESS_TRACE"]
            out = root / "frame"
            subprocess.run([CLI, "export-cpp", trace, "-o", out, "--verify"], check=True,
                           stdout=subprocess.DEVNULL)
            info = json.loads((out / "frame.json").read_text())
            self.assertEqual((info["profile"], info["readback"], info["draws"]),
                             ("renderheadless", "linear", 3))
            self.assertTrue(info["verified"])
            reference = root / "reference.rgba"
            subprocess.run([CLI, "play", trace, "-o", reference], check=True, capture_output=True)
            self.assertEqual(reference.stat().st_size, 1024 * 1024 * 4)
            self.assertEqual(reference.read_bytes(), (out / "frame.rgba").read_bytes())
