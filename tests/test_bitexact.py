"""The pass threshold is zero differing bits in raw RGBA, including hidden RGB."""

from pathlib import Path
import struct
import tempfile
import unittest

from bitexact import difference, image
import bundle
import full_stream
import reader


class BitExactTests(unittest.TestCase):
    def test_invisible_channels_are_checked(self):
        # First pixel has alpha=0. Its color bits must still count.
        reference = bytes((42, 71, 11, 0, 221, 15, 22, 255))
        for position in range(64):
            candidate = bytearray(reference)
            candidate[position // 8] ^= 1 << (position % 8)
            self.assertEqual(
                difference(reference, candidate),
                dict(bits=1, bytes=1, pixels=1, alpha_bytes=int(position // 8 in (3, 7))),
            )
        self.assertEqual(difference(reference, reference)["bits"], 0)
        with self.assertRaises(ValueError):
            difference(reference, reference[:-1])

    def test_reject_missing_alpha(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "missing.png"
            Image.new("RGB", (160, 90)).save(path)
            with self.assertRaises(ValueError):
                image(path)

    def test_presented_case_list(self):
        cases = Path(__file__).with_name("sascha90.txt").read_text().split()
        self.assertEqual(len(set(cases)), 90)
        self.assertIn("renderheadless", cases)
        self.assertNotIn("computeheadless", cases)

    def test_initialization_and_version(self):
        path = Path(__file__).resolve().parents[1] / "examples/triangle.pvrcbn"
        part = next(bundle.read_parts(path))[1]
        _, blocks = reader.blocks(part)
        raw = b"".join(part[a:b] for a, b in blocks)
        manifest = struct.pack("<4I", 0x04020007, 126, 0x404135, 0)
        header, start = full_stream._initialization(raw)
        self.assertEqual(struct.unpack("<QQI", header), (1, 2, 1 << 22))
        self.assertEqual(full_stream._initialization(manifest + raw), (header, start + 16))
        with self.assertRaises(ValueError):
            full_stream._initialization(manifest[:-4] + struct.pack("<I", 9999) + raw)

    def test_reject_wrong_version_and_corrupt_extension_count(self):
        for fields in [(0x04020007, 125, 0x404135, 0), (0x04020007, 126, 0x404135, 104, 0xFFFFFFFF, 0)]:
            with self.assertRaises(ValueError):
                full_stream._manifest_end(struct.pack("<" + "I" * len(fields), *fields))
