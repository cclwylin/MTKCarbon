"""Verify that earlier failures cannot be lost when advancing regression stages."""

import unittest

from regression_phase import phase
from repair_status import verdict
from vk_all import disposition


class PhaseTests(unittest.TestCase):
    def test_max_concurrent_is_allocation_stress(self):
        group = "dEQP-VK.api.object_management."
        for obj in ("compute_pipeline", "command_pool", "buffer_storage_large"):
            self.assertEqual(disposition(group + "max_concurrent." + obj), "stress")
        self.assertIsNone(disposition(group + "single.compute_pipeline"))
        self.assertIsNone(disposition("dEQP-VK.compute.basic.copy"))

    def setUp(self):
        self.repairs = {
            "ready": True,
            "counts": {"cross_error": {"driver_probe_vendor_record_error": 4}},
        }
        self.native = {"pending": 0, "other": 0}
        self.cross = {"pending_native_pass": 0}
        self.vk = {"current": None, "status": {"cross_error": 4, "pass": 100, "no_readback": 10}}
        self.gl = {"state": "Complete", "results": {"total": {"cross": {"Both": 50, "NoReference": 3}}}}
        self.progress = {
            "totals": {"native": self.native, "cross": self.cross},
            "workers": {"vk_cross": self.vk, "gles_cross": self.gl, "gles": {"awaiting_retry": 0}},
        }

    def test_advance_only_after_repair(self):
        self.native["pending"] = 1
        self.repairs["ready"] = False
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.repairs["ready"] = True
        self.assertEqual(phase(self.progress, self.repairs), "deqp")
        self.native["pending"] = 0
        self.cross["pending_native_pass"] = 2
        self.assertEqual(phase(self.progress, self.repairs), "deqp")
        self.cross["pending_native_pass"] = 0
        self.assertEqual(phase(self.progress, self.repairs), "benchmark")

    def test_errors_block_final_suite(self):
        for kind in ("mismatch", "cross_error", "missing_replay", "storage_limit"):
            self.vk["status"][kind] = self.vk["status"].get(kind, 0) + 1
            self.assertEqual(phase(self.progress, self.repairs), "repair")
            self.vk["status"][kind] -= 1
        self.gl["results"]["total"]["cross"]["OneDirection"] = 1
        self.assertEqual(phase(self.progress, self.repairs), "repair")

    def test_pending_work_does_not_hide_issues(self):
        self.native["pending"] = 500
        self.vk["status"]["mismatch"] = 1
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.vk["status"]["mismatch"] = 0
        self.gl["results"]["total"]["reference"] = {"ObservationFailed": 1}
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.gl["results"]["total"]["reference"] = {"NoReadback": 3}
        self.gl["results"]["total"]["pvr_to_mtk_result"] = {"DecodeError": 1}
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.gl["results"]["total"]["pvr_to_mtk_result"] = {"MissingReplayReadback": 3}
        self.assertEqual(phase(self.progress, self.repairs), "deqp")

    def test_driver_timing_requires_exact_case_identity(self):
        self.gl["results"]["total"]["cross"]["DriverTiming"] = 1
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.gl["driver_timing"] = ["dEQP-GLES2.functional.draw.random.1"]
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.gl["driver_timing"] = ["dEQP-GLES2.functional.flush_finish.wait"]
        self.assertEqual(phase(self.progress, self.repairs), "benchmark")

    def test_driver_probe_requires_evidence(self):
        row = {
            "case": "dEQP-VK.api.command_buffers.bad_inheritance_info_random",
            "index": 1,
            "native": "Pass",
            "status": "cross_error",
            "native_sha256": "a" * 64,
            "readbacks": 1,
            "pvr_to_mtk": {"error": "pvr exit -11 recorder"},
            "mtk_to_pvr": {"match": True, "capture_sha256": "a" * 64, "replay_sha256": "a" * 64},
        }
        before = {"case": row["case"], "index": row["index"]}
        self.assertEqual(verdict(row, before), "driver_probe_vendor_record_error")
        row["mtk_to_pvr"]["replay_sha256"] = "b" * 64
        self.assertEqual(verdict(row, before), "unresolved")
        row["mtk_to_pvr"]["replay_sha256"] = "a" * 64
        row["case"] = before["case"] = "dEQP-VK.api.other"
        self.assertEqual(verdict(row, before), "unresolved")

    def test_match_requires_every_hash(self):
        row = {
            "case": "some",
            "index": 0,
            "native": "Pass",
            "status": "pass",
            "native_sha256": "a" * 64,
            "readbacks": 1,
        }
        before = dict(row, status="mismatch")
        for d in ("mtk_to_pvr", "pvr_to_mtk"):
            row[d] = {"match": True, "capture_sha256": "a" * 64, "replay_sha256": "a" * 64}
        self.assertEqual(verdict(row, before), "both")
        row["pvr_to_mtk"]["replay_sha256"] = "b" * 64
        self.assertEqual(verdict(row, before), "unresolved")
