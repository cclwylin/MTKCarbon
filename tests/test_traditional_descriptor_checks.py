"""Check the scalar and array SSBOs in the traditional descriptor-buffer cases."""

import gzip
from hashlib import sha256
import json
from pathlib import Path
import struct
import unittest

from repair_status import current_verdict
from vk_all_cross import isolated


class TraditionalDescriptors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "reports/vk-descriptor-traditional.json.gz"
        data = json.loads(gzip.decompress(path.read_bytes()))
        cls.rows = data["results"]
        cls.empty = data["no_readback"]

    def test_singletons_use_the_complete_cts_output(self):
        self.assertEqual([r["index"] for r in self.rows], list(range(8785, 8792)))
        for row, first in zip(self.rows, (1, 1, 1, 1, 5, 3, 5), strict=True):
            with self.subTest(case=row["case"]):
                self.assertTrue(isolated(row["case"]))
                size = 4 if first == 1 else 64
                payload = b"".join(struct.pack("<I", first + i) for i in range(size // 4))
                self.assertEqual(row["native_sha256"], sha256(struct.pack("<Q", size) + payload).hexdigest())
                self.assertEqual(row["status"], "cross_error")
                self.assertEqual(current_verdict(row), "vendor_layout_play_unimplemented")

    def test_only_these_traditional_variants(self):
        self.assertEqual(self.empty["status"], "no_readback")
        for row in self.rows:
            name = row["case"]
            for other in (self.empty["case"], name + "_extra", name.replace("traditional", "sparse_binding"),
                          name.replace("traditional", "sparse_residency")):
                self.assertFalse(isolated(other))
                self.assertEqual(current_verdict(dict(row, case=other)), "unresolved")

    def test_agreeing_but_wrong_outputs_are_not_evidence(self):
        for row in self.rows:
            # A padded uvec4, the other buffer or a corrupt final word must
            # fail even if every recorded and replayed hash agrees.
            first = 5 if row["index"] == 8790 else 3
            for raw in (struct.pack("<Q4I", 16, 1, 0, 0, 0),
                        struct.pack("<Q16I", 64, *range(first, first + 16)),
                        struct.pack("<Q16I", 64, *range(5, 20), 0)):
                altered = json.loads(json.dumps(row).replace(row["native_sha256"], sha256(raw).hexdigest()))
                self.assertEqual(current_verdict(altered), "unresolved")

    def test_missing_or_ambiguous_evidence_stays_unresolved(self):
        for row in self.rows:
            for key in ("mtk_self", "vendor_self", "pvr_to_mtk", "mtk_to_pvr"):
                self.assertEqual(current_verdict(dict(row, **{key: {}})), "unresolved")
            for key in ("mtk_self", "vendor_self"):
                altered = dict(row, **{key: dict(row[key], batch_size=2)})
                self.assertEqual(current_verdict(altered), "unresolved")
            for key in ("vendor_self", "mtk_to_pvr"):
                altered = dict(row, **{key: dict(row[key], error="Unimplemented")})
                self.assertEqual(current_verdict(altered), "unresolved")
            for change in (dict(status="pass"), dict(native="Fail"), dict(readbacks=2)):
                self.assertEqual(current_verdict(dict(row, **change)), "unresolved")
