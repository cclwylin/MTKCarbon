"""Check empty mip definitions and the following framebuffer copies on the wire."""

import os
from pathlib import Path
import shlex
import struct
import subprocess
import tempfile
import unittest


class EmptyTextureTests(unittest.TestCase):
    def test_empty_client_mips_and_framebuffer_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "empty-texture"
            log = Path(tmp) / "events"
            subprocess.run([
                *shlex.split(os.getenv("CXX", "c++")), *shlex.split(os.getenv("CPPFLAGS", "")),
                "-std=c++17", Path(__file__).with_name("gles_empty_texture.cpp"), "-ldl", "-o", binary,
            ], check=True)
            env = {k: v for k, v in os.environ.items() if not k.startswith("MTK_GLES_")}
            result = subprocess.run([binary], env=dict(env, MTK_GLES_EVENTS=str(log)))
            if result.returncode == 77:
                raise unittest.SkipTest("GLES recorder headers unavailable")
            result.check_returncode()
            data = log.read_bytes()

        # A non-null client pointer has a token and an empty blob. The null
        # cleanup call has no event. Copies only carry their eight arguments.
        expected = bytearray()
        for target, level, w, h in ((0xDE1, 1, 0, 0), (0xDE1, 1, 0, 8),
                                    (0xDE1, 1, 16, 0), (0x8515, 0, 0, 0)):
            expected += struct.pack("<11I3Q", 0x102, 60, 0x02000069, target, level, 0x1908,
                                    w, h, 0, 0x1908, 0x1401, 0x10000, 0, 0)
        expected += struct.pack("<11IQ", 0x102, 44, 0x02000017, 0xDE1, 1, 0x1908, 2, 3, 16, 8, 0, 0)
        expected += struct.pack("<11IQ", 0x102, 44, 0x02000018, 0xDE1, 1, 4, 5, 6, 7, 8, 2, 0)
        self.assertEqual(data, bytes(expected))
