"""Regression gates are strict about test identity, byte length and native Pass."""

import gzip
from pathlib import Path
import struct
import tempfile
import unittest

import deqp_batch
import vk_groups


class RegressionGate(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def qpa(self, names, codes):
        path = self.root / "run.qpa"
        contents = "#sessionInfo releaseName " + deqp_batch.VERSION + "\n"
        for name, code in zip(names, codes, strict=True):
            contents += f'#beginTestCaseResult {name}\n<Result StatusCode="{code}">detail</Result>\n'
        path.write_text(contents + "#endSession\n")
        return path

    def test_native_selection(self):
        names = ["dEQP-VK.api." + str(i) for i in range(3)]
        codes = ["Pass", "NotSupported", "Fail"]
        path = self.qpa(names, codes)
        self.assertEqual(vk_groups.batch_status(path, names), codes)
        result = deqp_batch.native_screen(path, self.root / "native.csv")
        self.assertEqual(result, {"checked": 3, "skipped": 1, "native_failures": 1})
        for order in [names[:-1], names[::-1]]:
            with self.assertRaises(ValueError):
                vk_groups.batch_status(path, order)
        path.write_text(path.read_text().replace("#endSession", ""))
        with self.assertRaises(ValueError):
            vk_groups.batch_status(path, names)

    def test_batch_requires_thousand_distinct_passes(self):
        names = [str(i) for i in range(1000)]
        status = ["Pass"] * len(names)
        deqp_batch.qpa(self.qpa(names, status), names)
        for code in ["Fail", "NotSupported", "QualityWarning"]:
            with self.assertRaises(ValueError):
                deqp_batch.qpa(self.qpa(names, status[:-1] + [code]), names)
        names[-1] = names[0]
        with self.assertRaises(ValueError):
            deqp_batch.qpa(self.qpa(names, status), names)

    def test_host_ranges_do_not_ignore_tail_or_padding(self):
        a = struct.pack("<Q", 4) + b"\0\0\0\x01"
        b = struct.pack("<Q", 1) + b"\xff"
        self.assertEqual(vk_groups.groups(a + b + b, [1, 0, 2]), [a, b"", b + b])
        for raw in [a[:-1], a + b, bytes(8), struct.pack("<Q", 1 << 58)]:
            with self.assertRaises(ValueError):
                vk_groups.groups(raw, [1])

    def test_roster_uses_installed_groups(self):
        listing = self.root / "vk.gz"
        with gzip.open(listing, "wt") as f:
            f.write("GROUP: dEQP-VK.demo\nTEST: dEQP-VK.demo.a\nTEST: dEQP-VK.other.b\n")
        dest = self.root / "catalog"
        vk_groups.catalogue(listing, dest)
        self.assertEqual(sorted(p.stem for p in dest.glob("*.gz")), ["demo", "other"])
        with gzip.open(dest / "demo.gz", "rt") as f:
            self.assertEqual(f.read(), "dEQP-VK.demo.a\n")
