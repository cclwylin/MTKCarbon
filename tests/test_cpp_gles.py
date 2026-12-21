"""Exercise real GLES exports with Mesa. Build the recorder with make gles."""

from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

import cpp_gles
from gles_record import DISPLAY, OK, SURFACE, egl, metadata, pack, setup


ROOT = Path(__file__).resolve().parents[1]
MTK = ROOT / "MTKCarbon"
LIBS = ["-lEGL", "-lGLESv2"]
MESA = dict(os.environ, EGL_PLATFORM="surfaceless", LIBGL_ALWAYS_SOFTWARE="1", LP_NUM_THREADS="1")


class GlesExportTests(unittest.TestCase):
    def test_safe_literals(self):
        # Keep arbitrary shader bytes in the string literal, even before a digit.
        self.assertEqual(cpp_gles.quoted(b'"\\\xc0\x007\n'), r'"\042\134\300\0007\n"')

    def test_unsupported_call(self):
        calls = cpp_gles.Commands(Mock(), None)
        with self.assertRaisesRegex(ValueError, "unsupported.*glDispatchCompute"):
            calls.capture("glDispatchCompute", "uuu", (1, 1, 1), None)


@unittest.skipUnless(os.getenv("MTK_CPP_TEST") == "1", "set MTK_CPP_TEST=1 to build standalone projects")
class GlesCompileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.trace = self.path / "frame.pvrcbn"
        self.out = self.path / "export"
        self.out.mkdir()

    def execute(self, *args, cwd=None):
        result = subprocess.run(args, cwd=cwd or self.path, env=MESA, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result.stdout

    def capture(self, source, reference_flag, frames=1):
        if not (ROOT / "native/libgles.so").is_file():
            self.skipTest("build the GLES recorder with make gles")
        self.execute(os.getenv("CC", "cc"), "-std=c11", ROOT / "tests" / source, *LIBS, "-o", "app")
        native = self.execute("./app", reference_flag)
        self.execute(MTK, "record", "--profile", "gles", "--frames", str(frames),
                     "-o", self.trace, "--", "./app")
        return native

    def render(self):
        self.execute(os.getenv("CXX", "c++"), "-std=c++17", "main.cpp", *LIBS, "-o", "replay", cwd=self.out)
        return self.execute("./replay", cwd=self.out)

    def test_clear(self):
        commands = (setup(1, 1, 3, b"".join(pack("II", k, 8) for k in range(0x3021, 0x3025)))
                    + pack("I4fQ", 0x02000010, 1., 0., 0., 1., 0)
                    + pack("IIQ", 0x0200000F, 0x4000, 0)
                    + egl(20, "QQII", DISPLAY, SURFACE, OK, 1))
        self.trace.write_bytes(metadata() + pack("I", len(commands)) + commands)
        info = cpp_gles.export(self.trace, self.out)
        self.assertEqual((info["width"], info["height"], info["draws"]), (1, 1, 0))
        self.assertEqual(self.render(), bytes((255, 0, 0, 255)))

    def test_texture_edit(self):
        reference = self.capture("cpp_gles_texture.c", "--read")
        info = cpp_gles.export(self.trace, self.out)
        self.trace.unlink()  # Generated projects must be independent of the trace.
        self.assertEqual((info["width"], info["height"], info["draws"]), (160, 90, 1))
        self.assertEqual(info["sha256"], sha256(reference).hexdigest())
        self.assertEqual(self.render(), reference)
        path = self.out / "main.cpp"
        source = path.read_text()
        self.assertIn("glDrawElements(GL_TRIANGLES", source)
        self.assertIn('glGetUniformLocation(', source)
        path.write_text(source.replace("texture2D(image, uv) * tint", "vec4(1.0,0.0,1.0,1.0)"))
        edited = self.render()
        self.assertNotEqual(edited, reference)
        self.assertEqual(edited.count(bytes((255, 0, 255, 255))), 144 * 80)
        self.assertEqual(edited[:4], reference[:4])
        # Reject a truncated upload before the driver reads it.
        texture, = self.out.glob("data*.bin")
        texture.write_bytes(b"short")
        result = subprocess.run(["./replay"], cwd=self.out, env=MESA, capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(texture.name.encode(), result.stderr)
        self.assertFalse(result.stdout)

    def test_trimmed_client_arrays(self):
        reference = self.capture("trim_gles.c", "--all", 3)
        with self.assertRaisesRegex(ValueError, "single frame"):
            cpp_gles.export(self.trace, self.out)
        one = self.path / "one.pvrcbn"
        self.execute(MTK, "trim", self.trace, "--frame", "1", "-o", one)
        info = cpp_gles.export(one, self.out)
        # The trimmed stream retains the first three draws as state before frame 1.
        self.assertEqual(info["draws"], 6)
        size = 160 * 90 * 4
        self.assertEqual(self.render(), reference[size:2 * size])
