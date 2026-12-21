"""Check packed client spans written by the GLES layer without an EGL driver."""

import os
from pathlib import Path
import shlex
import struct
import subprocess
import tempfile
import unittest


def attribute(index, skip, data):
    return struct.pack("<IQQ", index, skip, len(data)) + data


class ClientDivisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "client-divisor"
            log = Path(tmp) / "events"
            subprocess.run([
                *shlex.split(os.getenv("CXX", "c++")), *shlex.split(os.getenv("CPPFLAGS", "")),
                "-std=c++17", Path(__file__).with_name("gles_client_divisor.cpp"), "-ldl", "-o", binary,
            ], check=True)
            env = {k: v for k, v in os.environ.items() if not k.startswith("MTK_GLES_")}
            result = subprocess.run([binary], env=dict(env, MTK_GLES_EVENTS=str(log)))
            if result.returncode == 77:
                raise unittest.SkipTest("GLES recorder headers unavailable")
            result.check_returncode()
            data = log.read_bytes()
        cls.packets = []
        while data:
            tag, size = struct.unpack_from("<II", data)
            if tag != 0x102 or size > len(data) - 8:
                raise AssertionError("invalid or rejected client draw packet")
            cls.packets.append(data[8:8 + size])
            data = data[8 + size:]
        if len(cls.packets) != 5:
            raise AssertionError("missing client draws")

    def check_draw(self, index, args, *clients):
        expected = args + struct.pack("<Q", len(clients)) + b"".join(clients) + bytes(8)
        self.assertEqual(self.packets[index], expected)

    def test_random_210_uses_instance_zero(self):
        # Four tightly packed unsigned shorts. The first vertex is 7, but
        # a divisor of 1 selects exactly the first eight bytes.
        self.check_draw(0, struct.pack("<4I", 0x02000028, 0, 7, 5), attribute(0, 0, bytes(range(8))))

    def test_mixed_divisors_keep_per_vertex_packed_offset(self):
        self.check_draw(1, struct.pack("<4I", 0x02000028, 0, 2, 2),
                        attribute(0, 0, bytes(range(8))),
                        attribute(1, 16, bytes(range(24, 32)) + bytes(range(36, 44))))

    def test_range_and_holes_apply_only_to_per_vertex_data(self):
        args = struct.pack("<6IQQ4B", 0x020000A7, 0, 3, 5, 2, 0x1401, 0x10000, 2, 5, 3, 0, 0)
        self.check_draw(2, args, attribute(0, 0, bytes(range(8))),
                        attribute(1, 24, bytes(range(36, 44)) + bytes(8) + bytes(range(60, 68))))

    def test_five_instances_divided_by_two_need_three_elements(self):
        self.check_draw(3, struct.pack("<5I", 0x020000A4, 0, 2, 2, 5),
                        attribute(0, 0, bytes(range(24))),
                        attribute(1, 16, bytes(range(24, 32)) + bytes(range(36, 44))))

    def test_es2_skips_unsupported_divisor_query(self):
        self.check_draw(4, struct.pack("<4I", 0x02000028, 0, 2, 2),
                        attribute(0, 16, bytes(range(16, 32))))
