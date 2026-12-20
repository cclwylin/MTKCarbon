"""Size reporting checks without a Vulkan driver or external recordings."""

import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from bitexact import fingerprint
from sascha_sizes import DIRECTIONS, compare, index_results, summary


class SaschaSizeTests(unittest.TestCase):
    def test_compare_members_and_reject_changed_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "renderheadless"
            work.mkdir()
            (work / "renderheadless.json").write_text(json.dumps([dict(passed=True)] * 10))
            results = []
            for i, direction in enumerate(DIRECTIONS):
                path = work / ("reference.pvrcbn", "mtk.pvrcbn")[i]
                with ZipFile(path, "w") as archive:
                    archive.writestr("0.calls.pvrcbn.part", b"A" * 100, ZIP_DEFLATED)
                    archive.writestr("0.data.pvrcbn.part", b"B" * (10 + i))
                results.append(dict(
                    sample=work.name, direction=direction, variant="original", passed=True,
                    different_bits=0, live_sha256="same", trace_sha256=fingerprint(path),
                    trace_bytes=path.stat().st_size,
                ))
            indexed = index_results(reversed(results), [work.name])
            row = compare(root, work.name, indexed)
            self.assertEqual(row["delta_bytes"], 1)
            self.assertEqual(row["pvr_uncompressed_bytes"], 110)
            self.assertEqual(row["mtk_uncompressed_bytes"], 111)
            self.assertEqual(row["pvr_zip_methods"], "0|8")
            self.assertLess(row["pvr_compressed_bytes"], row["pvr_bytes"])
            path.write_bytes(b"!" * path.stat().st_size)
            with self.assertRaisesRegex(ValueError, "capture differs"):
                compare(root, work.name, indexed)

    def test_reject_missing_duplicate_or_failed_direction(self):
        row = dict(sample="x", direction=DIRECTIONS[0], passed=True, different_bits=0)
        other = dict(row, direction=DIRECTIONS[1], passed=False)
        for results in ([row], [row, row], [row, other]):
            with self.subTest(results=results), self.assertRaises(ValueError):
                index_results(results, ["x"])

    def test_signed_and_absolute_differences(self):
        rows = [
            dict(sample=name, pvr_bytes=pvr, mtk_bytes=pvr + delta, delta_bytes=delta,
                 delta_pct=100 * delta / pvr, pvr_uncompressed_bytes=0, mtk_uncompressed_bytes=0)
            for name, pvr, delta in [("large", 2000, 20), ("small", 100, -15)]
        ]
        result = summary(rows)
        self.assertEqual(result["delta_bytes"], 5)
        self.assertEqual(result["sum_absolute_delta_bytes"], 35)
        self.assertEqual(result["largest_absolute_delta"]["sample"], "large")
        self.assertEqual(result["largest_relative_delta"]["delta_pct"], -15)
        self.assertEqual(result["within_one_percent"], 1)
