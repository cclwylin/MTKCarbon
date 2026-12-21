"""Verify that earlier failures cannot be lost when advancing regression stages."""

import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from regression_phase import current_phase, phase
from repair_status import MovingFamily, current_api, current_verdict, verdict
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

    def test_verified_fd_playback_failures_remain_cross_errors(self):
        self.native["pending"] = 500
        self.repairs["counts"]["cross_error"]["vendor_fd_play_unimplemented"] = 10
        self.vk["status"]["cross_error"] = 14
        self.assertEqual(phase(self.progress, self.repairs), "deqp")
        for count in (13, 15):
            self.vk["status"]["cross_error"] = count
            self.assertEqual(phase(self.progress, self.repairs), "repair")

    def test_binding_error_counts_are_audited_separately(self):
        self.native["pending"] = 500
        self.vk["status"]["cross_error"] = 6
        binding = {"ready": True, "counts": {"cross_error": {"vendor_layout_play_unimplemented": 2}}}
        self.assertEqual(phase(self.progress, self.repairs), "repair")
        self.assertEqual(phase(self.progress, self.repairs, binding), "deqp")
        self.assertEqual(phase(self.progress, self.repairs, dict(binding, ready=False)), "repair")
        self.vk["status"]["cross_error"] += 1
        self.assertEqual(phase(self.progress, self.repairs, binding), "repair")

    @patch("regression_phase.time.sleep")
    @patch("regression_phase.current_api")
    @patch("regression_phase.current_family")
    @patch("regression_phase.snapshot")
    def test_moving_binding_journal_retries_but_invalid_rows_still_fail(self, snapshot, family, api, sleep):
        self.native["pending"] = 500
        self.vk["status"]["cross_error"] += 1
        self.vk["families"] = {"api": {}, "binding_model": {"status": {"cross_error": 1}}}
        snapshot.return_value = self.progress
        api.return_value = self.repairs
        verified = {"ready": True, "counts": {"cross_error": {"vendor_layout_play_unimplemented": 1}}}
        family.side_effect = [MovingFamily(), verified]
        self.assertEqual(current_phase(Path(".")), "deqp")
        self.assertEqual(snapshot.call_count, 2)
        family.side_effect = MovingFamily()
        with self.assertRaises(MovingFamily):
            current_phase(Path("."))
        self.assertEqual(snapshot.call_count, 7)
        family.side_effect = ValueError("duplicate")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            current_phase(Path("."))
        self.assertEqual(snapshot.call_count, 8)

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


class CurrentRunTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.file = self.root / "batches/api/00000123.json.gz"
        self.file.parent.mkdir(parents=True)
        digest = "a" * 64
        self.row = {
            "case": "dEQP-VK.api.command_buffers.bad_inheritance_info_invalid_type",
            "index": 123, "native": "Pass", "native_sha256": digest, "readbacks": 1,
            "status": "cross_error",
            "pvr_to_mtk": {"error": "pvr exit 0 PVRCarbon|ERROR: Invalid address"},
            "mtk_to_pvr": {"match": True, "replay_sha256": digest, "capture_sha256": digest},
        }

    def check_rows(self, rows, **status):
        self.file.write_bytes(gzip.compress(json.dumps({"rows": rows}).encode()))
        return current_api(self.root, {"checked": sum(status.values()), "status": status})

    def test_current_cohort_keeps_evidence_for_vendor_error(self):
        missing = {"case": "dEQP-VK.api.query", "status": "no_readback", "index": 124, "native": "Pass"}
        result = self.check_rows([self.row, missing], cross_error=1, no_readback=1)
        self.assertTrue(result["ready"])
        self.assertEqual(result["counts"]["cross_error"]["driver_probe_vendor_record_error"], 1)
        self.row["mtk_to_pvr"]["capture_sha256"] = "b" * 64
        self.assertFalse(self.check_rows([self.row], cross_error=1)["ready"])

    def fd_row(self, operation="dup", allocation="dedicated"):
        diagnostic = "exit 1 PVRCarbon|ERROR: Failed to play vkGetMemoryFdKHR (Frame 0 Call {}): 'Unimplemented'"
        return dict(
            self.row,
            case=f"dEQP-VK.api.external.memory.opaque_fd.{allocation}.host_visible.{operation}",
            readbacks=4 if operation == "import_twice" else 2,
            pvr_to_mtk=self.row["mtk_to_pvr"].copy(),
            mtk_to_pvr={"match": False, "error": "pvrplay " + diagnostic.format(57),
                        "capture_sha256": self.row["native_sha256"]},
            vendor_self={"match": False, "error": "pvrself " + diagnostic.format(60), "batch_size": 1},
        )

    def test_fd_playback_limit_requires_the_specific_case_and_all_readbacks(self):
        rows = [self.fd_row(op, alloc) for alloc in ("dedicated", "suballocated")
                for op in ("dup", "dup2", "dup3", "import_twice", "send_over_socket")]
        for i, row in enumerate(rows):
            row["index"] = i
        result = self.check_rows(rows + [self.row], cross_error=11)
        self.assertTrue(result["ready"])
        self.assertEqual(result["counts"]["cross_error"], {
            "vendor_fd_play_unimplemented": 10, "driver_probe_vendor_record_error": 1,
        })
        for invalid in (self.fd_row("dup4"), self.fd_row("import_multiple_times"),
                        dict(self.fd_row("import_twice"), readbacks=2),
                        dict(self.fd_row(), readbacks=4), dict(self.fd_row(), status="pass"),
                        dict(self.fd_row(), status="mismatch"), dict(self.fd_row(), vendor_self={})):
            self.assertEqual(current_verdict(invalid), "unresolved")

    def test_fd_failure_requires_identical_captures_and_an_isolated_self_play_error(self):
        for side, key, value in (
            ("mtk_to_pvr", "capture_sha256", "b" * 64), ("mtk_to_pvr", "match", True),
            ("pvr_to_mtk", "replay_sha256", "b" * 64), ("pvr_to_mtk", "capture_sha256", "b" * 64),
            ("vendor_self", "batch_size", 2), ("vendor_self", "match", True),
        ):
            row = self.fd_row()
            row[side][key] = value
            self.assertEqual(current_verdict(row), "unresolved")
        for side in ("mtk_to_pvr", "vendor_self"):
            for old, new in (("Call ", "Call 0"), ("Frame 0", "Frame 1"), ("exit 1", "exit 0"),
                             ("vkGetMemoryFdKHR", "vkGetMemoryFdPropertiesKHR"),
                             ("Unimplemented", "Unimplemented: other"), ("pvr", "other")):
                row = self.fd_row()
                row[side]["error"] = row[side]["error"].replace(old, new)
                self.assertEqual(current_verdict(row), "unresolved")

    def test_unverified_pass_does_not_advance(self):
        self.row["status"] = "pass"
        self.assertFalse(self.check_rows([self.row], **{"pass": 1})["ready"])
        self.row["pvr_to_mtk"] = self.row["mtk_to_pvr"].copy()
        self.assertTrue(self.check_rows([self.row], **{"pass": 1})["ready"])

    def test_no_readback_cannot_hide_a_direction_error(self):
        self.row["status"] = "no_readback"
        self.row.pop("readbacks")
        with self.assertRaisesRegex(ValueError, "inconsistent no-readback"):
            self.check_rows([self.row], no_readback=1)

    def test_checkpoint_must_match_summary_and_identity(self):
        with self.assertRaisesRegex(ValueError, "summary"):
            self.check_rows([self.row], cross_error=2)
        for second in (dict(self.row, index=124), dict(self.row, case="dEQP-VK.api.other")):
            with self.assertRaisesRegex(ValueError, "duplicate"):
                self.check_rows([self.row, second], cross_error=2)
