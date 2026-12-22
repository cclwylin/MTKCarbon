"""Cross-check image boundaries independently of the whole-case digest."""
from hashlib import sha256
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from vk_output import CROSS, SELF, RANDOM_PREFIX, note_outputs, matching, verified_outputs, ranges, storage_counts


def pack(*data):
    return b"".join(struct.pack("<Q", len(blob)) + blob for blob in data)


class ImageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.names = [RANDOM_PREFIX + str(i) for i in range(3)]
        self.rows = {n: dict(case=n, status="pass", readbacks=3) for n in self.names}
        self.copies = "8 8 0\n1 1 0\n1 1 4\n" * 3
        self.raw = [pack(bytes([i]) * 256, b"descriptor", b"12345678padding") for i in range(3)]

    def observe(self, tag, frames):
        (self.path / (tag + ".copies")).write_text(self.copies)
        note_outputs(self.rows, self.names, frames, self.path, tag, True)

    def test_hash_pixels_separately_including_repeated_and_small_images(self):
        for tag in CROSS:
            self.observe(tag, self.raw)
        for i, row in enumerate(self.rows.values()):
            self.assertTrue(verified_outputs(row))
            expected = [sha256(v).hexdigest() for v in (bytes([i]) * 256, b"1234", b"5678")]
            self.assertTrue(all(row["image_sha256"][tag] == expected for tag in CROSS))
        row = self.rows[self.names[0]]
        row["image_sha256"]["pvrplay"].pop()
        self.assertFalse(verified_outputs(row))

    def test_one_changed_pixel_in_the_middle_case_fails_only_that_case(self):
        for tag in CROSS:
            self.observe(tag, self.raw)
        for new in (pack(b"x" + bytes([1]) * 255, b"descriptor", b"12345678padding"),
                    pack(bytes([1]) * 256, b"descriptor", b"12345679padding")):
            self.observe("mtkplay", [self.raw[0], new, self.raw[2]])
            self.assertEqual([verified_outputs(r) for r in self.rows.values()], [True, False, True])
            self.assertFalse(matching(self.rows[self.names[1]], "mtkplay"))

    def test_mtk_self_and_extra_sbt_invalidation_do_not_create_an_image(self):
        frames = [pack(b"sbt") + r for r in self.raw]
        for tag in SELF:
            self.observe(tag, frames)
        for row in self.rows.values():
            row.update(status="mtk_only", readbacks=4)
            self.assertTrue(verified_outputs(row))
            self.assertEqual(len(row["image_sha256"]["native"]), 3)
            self.assertEqual(len(row["range_sha256"]["native"]), 4)

    def test_only_ranges_for_untyped_data_and_no_hash_for_no_readback(self):
        names = ["dEQP-VK.compute." + str(i) for i in range(2)]
        rows = {n: dict(case=n, status="pass", readbacks=2) for n in names}
        for tag in CROSS:
            note_outputs(rows, names, [pack(b"x", b"y"), b""], self.path, tag, False)
        self.assertTrue(verified_outputs(rows[names[0]]))
        self.assertNotIn("image_sha256", rows[names[0]])
        self.assertNotIn("range_sha256", rows[names[1]])

    def test_reject_truncated_raw_or_ambiguous_copies(self):
        for data in (b"a", pack(b""), pack(b"abc")[:-1]):
            with self.assertRaises(ValueError):
                list(ranges(data))
        path = self.path / "invalid.copies"
        for text in ("8 8 0\n", "1 1 0\n", "8 8 0\n1 1 4\n", self.copies):
            path.write_text(text)
            with self.assertRaises(ValueError):
                storage_counts(path, 1)
        with self.assertRaisesRegex(ValueError, "invalid descriptor"):
            self.observe("native", [pack(b"x", b"y", b"z")] * 3)
