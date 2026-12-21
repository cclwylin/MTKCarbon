"""Check the capture layer's first-unmap coalescing without a Vulkan device."""

import os
from pathlib import Path
import shlex
import struct
import subprocess
import tempfile
import unittest


class MappingTests(unittest.TestCase):
    def test_zero_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "mapping"
            source = Path(__file__).with_name("full_mapping.cpp")
            subprocess.run([
                *shlex.split(os.getenv("CXX", "c++")), *shlex.split(os.getenv("CPPFLAGS", "")),
                "-std=c++17", str(source), "-o", str(binary),
            ], check=True)
            for mode in ("initial", "large", "nonzero", "raw", "submit", "flush", "invalidate", "free",
                         "optimal", "explicit", "alias", "destroy", "suballocation",
                         "linear", "linear_copy", "linear_flush", "linear_alias",
                         "linear_initialized", "linear_source"):
                with self.subTest(mode=mode):
                    self.check_upload(binary, mode)

    def check_upload(self, binary, mode):
        log = binary.with_suffix(".log." + mode)
        data = binary.with_suffix(".data." + mode)
        env = dict(os.environ, MTK_FULL_LOG=str(log))
        env.pop("MTK_FULL_DATA", None)
        env.pop("MTK_FULL_DEVICE_LINEAR_COPIES", None)
        if mode.startswith("linear_"):
            env["MTK_FULL_DEVICE_LINEAR_COPIES"] = "1"
        if mode != "raw":
            env["MTK_FULL_DATA"] = str(data)
        subprocess.run([binary, mode], env=env, check=True)
        if mode in ("optimal", "linear_copy"):
            self.assertFalse(log.exists())
            self.assertFalse(data.exists())
            return
        calls = log.read_bytes()
        token = struct.unpack_from("<Q", calls, 4)[0]
        self.assertNotEqual(token, 0)

        def header(offset, length):
            return struct.pack("<IQQQ", 0x04020003, token, offset, length)

        page = 4096
        if mode in ("explicit", "alias", "destroy", "suballocation") or mode.startswith("linear"):
            self.assertEqual(calls, header(0, page) + b"\x07" + bytes(page - 1))
            self.assertFalse(data.exists())
            return
        first = b"\x02" + bytes(page - 1)
        tail = b"\x04\0\0"
        if mode == "large":
            payload = first + bytes(66 * page) + tail
            self.assertEqual(calls, header(page, (1 << 64) - 1))
            self.assertEqual(data.read_bytes(), struct.pack("<II", 1, len(payload)) + payload)
            return
        if mode == "initial":
            payload = first + bytes(2 * page) + tail
            expected = header(page, len(payload)) + payload
        else:
            expected = header(page, page) + first + header(4 * page, len(tail)) + tail
        self.assertEqual(calls, expected + b"\0")  # inline tail aligned to four bytes
        self.assertFalse(data.exists())


if __name__ == "__main__":
    unittest.main()
