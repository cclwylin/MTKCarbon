"""Exercise real GLES exports with Mesa. Build the recorder with make gles."""

import ctypes as C
from hashlib import sha256
import os
import struct
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

import cpp_export
import cpp_gles
from gles_record import DISPLAY, OK, SURFACE, egl, metadata, pack, setup


ROOT = Path(__file__).resolve().parents[1]
MTK = ROOT / "MTKCarbon"
LIBS = ["-lEGL", "-lGLESv2"]
MESA = dict(os.environ, EGL_PLATFORM="surfaceless", LIBGL_ALWAYS_SOFTWARE="1", LP_NUM_THREADS="1")


class GlesExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.calls = cpp_gles.Commands(Mock(), Path(tmp.name))

    def test_safe_literals(self):
        # Keep arbitrary shader bytes in the string literal, even before a digit.
        self.assertEqual(cpp_gles.quoted(b'"\\\xc0\x007\n'), r'"\042\134\300\0007\n"')

    def test_nonfinite_uniform_bits(self):
        for bits in (0x7f800000, 0xff800000, 0x7fc12345):
            value, = struct.unpack("<f", struct.pack("<I", bits))
            self.calls.capture("glUniform1f", "if", (-1, value), None)
            self.assertIn(f"floatFromBits(0x{bits:08x}u)", self.calls.lines[-1])

    def test_unsupported_call(self):
        with self.assertRaisesRegex(ValueError, "unsupported.*glProgramBinary"):
            self.calls.capture("glProgramBinary", "uupi", (1, 0, b"data", 4), None)

    def test_uniform_block_lookup(self):
        self.calls.capture("glCreateProgram", "", (), 17)
        self.calls.capture("glGetUniformBlockIndex", "up", (17, b"cameraConsts"), 2)
        self.calls.capture("glUniformBlockBinding", "uuu", (17, 2, 1), None)
        binding = self.calls.lines[-1]
        self.assertIn("glUniformBlockBinding(", binding)
        self.assertIn("glGetUniformBlockIndex(", binding)
        self.assertIn('"cameraConsts"', binding)
        self.assertNotIn("(17,", binding)

    def test_lazy_buffer_lifetime(self):
        names = (C.c_uint * 1)(9)
        self.calls.capture("glClear", "u", (0x4000,), None)
        self.calls.capture("glGenBuffers", "ip", (1, names), None)
        self.calls.capture("glBindBuffer", "uu", (0x8892, 9), None)
        frame = Mock(commands=self.calls, swap_end=None)
        setup, roi, _ = cpp_gles.Frame.split(frame, None)
        self.assertEqual(setup, [self.calls.lines[1]])
        self.assertEqual(roi, self.calls.lines[::2])
        # Buffer names destroyed in the frame must be recreated each time.
        self.calls.capture("glDeleteBuffers", "ip", (1, names), None)
        self.assertEqual(cpp_gles.Frame.split(frame, None), ([], self.calls.lines, []))

    def test_repeated_checkpoint_and_teardown(self):
        # The first packet emits three calls and the second emits none.
        # One checkpoint buffer needs three packets including binding restore.
        self.calls.lines = ["setup1", "setup2", "setup3", "bind", "upload", "restore", "draw", "swap", "close"]
        frame = Mock(commands=self.calls, swap_end=7, offsets=[0, 3, 3, 4, 5, 6, 7, 8, 9])
        roi = dict(first_uid=5, last_uid=6)
        meta = dict(regions=dict(frame_roi=roi, checkpoint_buffers=1))
        setup, render, teardown = cpp_gles.Frame.split(frame, meta)
        self.assertEqual(setup, self.calls.lines[:3])
        self.assertEqual(render, self.calls.lines[3:8])
        self.assertEqual(teardown, ["close"])
        roi["last_uid"] = 5
        with self.assertRaisesRegex(ValueError, "swap"):
            cpp_gles.Frame.split(frame, meta)

    def test_map_is_read_only(self):
        self.calls.capture("glMapBufferRange", "uqqu", (0x8F3F, 0, 16, 1), 1234567)
        self.calls.capture("glUnmapBuffer", "u", (0x8F3F,), 1)
        self.assertNotIn("1234567", "\n".join(self.calls.lines))
        with self.assertRaises(ValueError):
            self.calls.capture("glMapBufferRange", "uqqu", (0x8F3F, 0, 16, 2), 1234567)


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

    def project(self, trace):
        info = cpp_gles.export(trace, self.out)
        cpp_export.build_files(self.out, dict(info, profile="gles", output="frame.rgba"))
        self.size = info["width"], info["height"]
        return info

    def render(self):
        from PIL import Image

        self.execute("make", "-s", cwd=self.out)
        frame = self.execute("./replay", cwd=self.out)
        # Raw GLES rows start at the bottom. PNG rows start at the top.
        expected = Image.frombytes("RGBA", self.size, frame).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        for count in (1, 2):
            if count > 1:
                self.assertEqual(self.execute("./replay", "--repeat", "2", cwd=self.out), frame * 2)
            paths = [self.out / f"frame_{i:04d}.png" for i in range(count)]
            self.assertEqual(sorted(self.out.glob("*.png")), paths)
            for path in paths:
                with Image.open(path) as image:
                    self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGBA", self.size))
                    self.assertEqual(image.tobytes(), expected.tobytes())
                path.unlink()
        return frame

    def test_clear(self):
        commands = (setup(1, 1, 3, b"".join(pack("II", k, 8) for k in range(0x3021, 0x3025)))
                    + pack("I4fQ", 0x02000010, 1., 0., 0., 1., 0)
                    + pack("IIQ", 0x0200000F, 0x4000, 0)
                    + egl(20, "QQII", DISPLAY, SURFACE, OK, 1))
        self.trace.write_bytes(metadata() + pack("I", len(commands)) + commands)
        info = self.project(self.trace)
        self.assertEqual((info["width"], info["height"], info["draws"]), (1, 1, 0))
        self.assertEqual(self.render(), bytes((255, 0, 0, 255)))

    def test_texture_edit(self):
        reference = self.capture("cpp_gles_texture.c", "--read")
        info = self.project(self.trace)
        self.trace.unlink()  # Generated projects must be independent of the trace.
        self.assertEqual((info["width"], info["height"], info["draws"]), (160, 90, 1))
        self.assertEqual(info["sha256"], sha256(reference).hexdigest())
        self.assertEqual(self.render(), reference)
        path = self.out / "init.cpp"
        source = path.read_text()
        roi = (self.out / "roi.cpp").read_text()
        self.assertIn("void init()", source)
        self.assertIn("void teardown()", source)
        self.assertIn("void roi()", roi)
        self.assertIn("glDrawElements(GL_TRIANGLES", roi)
        self.assertNotIn("glDrawElements(", source)
        self.assertIn("glGetUniformLocation(", source + roi)
        self.assertIn("texture2D(image, uv) * tint", source)
        self.assertNotIn("glCompileShader(", roi)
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
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "single frame"):
            cpp_gles.export(self.trace, Path(tmp))
        one = self.path / "one.pvrcbn"
        self.execute(MTK, "trim", self.trace, "--frame", "1", "-o", one)
        info = self.project(one)
        # The trimmed stream retains the first three draws as state before frame 1.
        self.assertEqual(info["draws"], 6)
        size = 160 * 90 * 4
        self.assertEqual(self.render(), reference[size:2 * size])
