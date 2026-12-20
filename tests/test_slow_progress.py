"""Only a native single-draw watchdog stop can use the time exclusion."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from progress import FILES, markdown, native, snapshot
from regression_phase import phase


class SlowProgressTests(unittest.TestCase):
    def setUp(self):
        counts = {"Pass": 1, "SlowTimeout": 2}
        self.vk = dict(workloads=3, entered=3, completed=1, unentered=0, native=counts)
        self.gl = dict(catalog=3, resolved=3, complete_qpa=1, pending=0, statuses=counts)

    def test_only_completed_qpa_counts(self):
        for group, field in ((self.vk, "completed"), (self.gl, "complete_qpa")):
            result = native(group)
            self.assertEqual(result["processed"], 3)
            self.assertEqual(result["complete_qpa"], 1)
            self.assertEqual(result["slow_skipped"], 2)
            self.assertEqual(result["pass"], 1)
            for key in ("fail", "other", "pending", "not_supported"):
                self.assertEqual(result[key], 0)
            with self.assertRaisesRegex(ValueError, "native counters"):
                native({**group, field: 3})

    def report(self):
        # One real Pass per API. Only that case has both replay directions.
        vk_cross = dict(
            current=None, native_pass=1, checked=1, pending=0, status={"pass": 1},
            directions={"pvr_to_mtk": {"pass": 1}, "mtk_to_pvr": {"pass": 1}},
            cs_by_name={"pass": 1}, families={"compute": {"status": {"pass": 1}}},
            vendor_binary_diagnostic_cases={},
        )
        matched = dict(
            cross={"Both": 1}, reference={"Comparable": 1},
            pvr_to_mtk_result={"Match": 1}, mtk_to_pvr_result={"Match": 1},
            pvr_record={"Pass": 1}, mtk_record={"Pass": 1},
        )
        sources = {
            "vk": dict(catalogue=3, all=self.vk, compute=self.vk, cs_by_name=self.vk, excluded={}),
            "gles": dict(installed=3, total=self.gl, compute=self.gl, excluded={}, awaiting_retry=0),
            "vk_cross": vk_cross,
            "gles_cross": dict(state="Complete", native_pass=1, attempted=1, pending=0,
                               results={"total": matched, "compute": matched}),
        }
        data = {Path(FILES[k]): json.dumps(dict(row, updated_utc="test")).encode()
                for k, row in sources.items()}
        with patch.object(Path, "read_bytes", autospec=True, side_effect=data.__getitem__):
            return snapshot(Path("."))

    def test_skip_is_terminal_without_cross_credit(self):
        report = self.report()
        self.assertEqual(report["totals"]["native"]["slow_skipped"], 4)
        self.assertEqual(report["totals"]["cross"]["both"], 2)
        self.assertEqual(report["totals"]["cross"]["no_reference"], 0)
        for group in report["compute"].values():
            self.assertEqual(group["native"]["slow_skipped"], 2)
            self.assertEqual(group["cross"]["checked"], 1)
        self.assertIn("單次繪製逾 5 秒", markdown(report))
        self.assertEqual(phase(report, {"ready": True, "counts": {}}), "benchmark")

    def test_other_stops_and_cross_errors_still_block(self):
        ready = {"ready": True, "counts": {}}
        for status, completed in (("Interrupted", 1), ("SlowSkip", 2)):
            self.vk.update(native={"Pass": 1, "SlowTimeout": 1, status: 1}, completed=completed)
            report = self.report()
            self.assertEqual(report["totals"]["native"]["other"], 1)
            self.assertEqual(phase(report, ready), "repair")
        self.vk.update(native=self.gl["statuses"], completed=1)
        for api in ("vk_cross", "gles_cross"):
            report = self.report()
            worker = report["workers"][api]
            if api == "vk_cross":
                worker["status"] = {"slow_skip": 1}
            else:
                worker["results"]["total"]["cross"] = {"SlowSkip": 1}
            self.assertEqual(phase(report, ready), "repair")
