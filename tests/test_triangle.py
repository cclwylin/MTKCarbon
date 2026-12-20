"""Use only independently generated MTKCarbon examples, no original SDK needed."""

from hashlib import sha256
from pathlib import Path
import struct
import unittest

import bundle
import reader
import triangle
import triangle_writer

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def part(name):
    return next(bundle.read_parts(EXAMPLES / (name + ".pvrcbn")))[1]


class TriangleTests(unittest.TestCase):
    def test_changed_operand(self):
        original = part("triangle")
        blank = part("no_draw")
        (draw,) = [c for c in reader.index(original)["candidates"] if c["name"] == "vkCmdDrawIndexed"]
        self.assertEqual(draw["args"]["indexCount"], 3)
        patched = bytearray(original)
        struct.pack_into("<I", patched, draw["offset"] + 12, 0)
        self.assertEqual(patched, blank)
        self.assertEqual(triangle_writer.encode(triangle.decode(blank)), blank)

    def test_invalid_inputs(self):
        for offset, value in [(0, 161), (24, 4), (108, 3), (312, 0), (120, 0x7FC00000)]:
            data = bytearray(triangle.decode(part("triangle")))
            struct.pack_into("<I", data, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                triangle_writer.encode(data)
        bad = bytearray(part("triangle"))
        bad[bad.index(b"\x03\x02\x23\x07")] = 0
        with self.assertRaises(ValueError):
            triangle.decode(bytes(bad))

    def test_replay(self):
        w, h, image = triangle.run(part("triangle"))
        self.assertEqual((w, h), (160, 90))
        # Pixel interpolation precision may differ on other devices.
        self.assertEqual(len(image), 57600)
        self.assertNotEqual(image, bytes([0, 0, 51, 255]) * 14400)
        self.assertEqual(triangle.run(part("no_draw"))[2], bytes([0, 0, 51, 255]) * 14400)

    def test_vertex_input_affects_output(self):
        data = bytearray(triangle.decode(part("triangle")))
        color = struct.unpack_from("<f", data, 48)[0]
        struct.pack_into("<f", data, 48, 1.0 - color)
        changed = triangle_writer.encode(data)
        self.assertNotEqual(
            sha256(triangle.run(changed)[2]).digest(), sha256(triangle.run(part("triangle"))[2]).digest()
        )
