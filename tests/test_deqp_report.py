"""Audit the report from small, independent worker journals."""

import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import deqp_report as report
import progress
import vk_all


class ReportTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.vk = self.root / "fullvk-cross/batches/api/00000000.json.gz"
        self.gl = self.root / "fullgles-cross/batches/00000001.json.gz"
        self.handoff = self.root / "handoff.md"
        self.history = "本次從 此處保留。\n\nVulkan compute 的舊紀錄。\n## Sascha\n"
        self.handoff.write_text("# 測試\n\n已過期\n\n" + self.history)
        self.path = self.root / report.REPORT
        sha = "a" * 64
        ok = dict(match=True, capture_sha256=sha, replay_sha256=sha)
        self.vendor = dict(
            case="dEQP-VK.api.command_buffers.bad_inheritance_info_random", index=0,
            status="cross_error", native="Pass", readbacks=1, native_sha256=sha,
            pvr_to_mtk=dict(match=False, error="pvr exit -11 vendor log"), mtk_to_pvr=ok,
        )
        vk_rows = [
            self.vendor, dict(self.vendor, case="dEQP-VK.api.draw", index=1, status="pass", pvr_to_mtk=ok),
            dict(case="dEQP-VK.api.copy", index=2, status="mismatch"),
        ]
        self.save(self.vk, dict(rows=vk_rows))
        timing = sorted(report.DRIVER_TIMING)[0]
        self.typed = dict(
            name="compute", cross="Both", reference="Comparable", images=0,
            pvr_to_mtk_result="Match", mtk_to_pvr_result="Match", reference_sha256=sha,
            mtk_play_sha256=sha, mtk_live_sha256=sha, pvr_play_sha256=sha, typed_sha256=sha,
            reads=[["90d2", 16]], pvr_play_reads=[["90d2", 16]],
        )
        self.gl_rows = [
            self.typed,
            dict(name=timing, cross="DriverTiming", reference="ExcludedDriver",
                 pvr_to_mtk_result="Skipped", mtk_to_pvr_result="Skipped"),
            dict(name="query", cross="NoReference", reference="NoReadback",
                 pvr_to_mtk_result="MissingReplayReadback", mtk_to_pvr_result="MissingCaptureReadback"),
            # This row has not yet been published in the summary.
            dict(name="next"),
        ]
        self.save(self.gl, self.gl_rows)
        stats = dict(processed=8, eligible=15, fail=1, slow_skipped=0, **{"pass": 6})
        checks = dict(checked=6, both=2, one_direction=1, no_reference=1, pending_native_pass=0)
        status = {"pass": 1, "cross_error": 1, "mismatch": 1}
        vk = dict(
            status=status, current="api", families={"api": dict(status=status, checked=3)},
            directions={"pvr_to_mtk": {"pass": 1}, "mtk_to_pvr": {"pass": 2}},
        )
        total = dict(cross=dict(Both=1, DriverTiming=1, NoReference=1),
                     pvr_to_mtk_result={"Match": 1}, mtk_to_pvr_result={"Match": 1})
        gl = dict(results=dict(total=total), attempted=3, driver_timing=[timing])
        self.state = dict(updated_utc="2026-12-20T21:53:44Z", totals=dict(native=stats, cross=checks),
                          apis={}, workers={"vk": {}, "vk_cross": vk, "gles_cross": gl})
        for worker in self.state["workers"].values():
            worker["updated_utc"] = self.state["updated_utc"]
        mock = patch.object(report, "snapshot", return_value=self.state)
        self.snapshot = mock.start()
        self.addCleanup(mock.stop)

    @staticmethod
    def save(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(json.dumps(data).encode()))

    def test_dry_run_and_repeated_updates(self):
        text = report.update(self.root, self.root)
        self.assertFalse(self.path.exists())
        self.assertIn("已過期", self.handoff.read_text())
        self.assertIn("2026-12-21 05:53:44", text)
        report.update(self.root, self.root, write=True)
        data = json.loads(self.path.read_text())
        self.assertEqual(len(data["driver_timing"]), 1)
        self.assertEqual(data["verified_outputs"]["GLES_typed_bytes"], 16)
        self.assertEqual(data["verified_outputs"]["Vulkan"], 1)
        self.assertEqual(len(data["vendor_recording_failures"]), 1)
        self.assertNotIn("vendor log", self.path.read_text())
        self.assertEqual(data["unresolved"], [{"case": "dEQP-VK.api.copy", "status": "mismatch"}])
        self.state["totals"]["native"]["processed"] += 10
        report.update(self.root, self.root, write=True)
        self.assertEqual(json.loads(self.path.read_text())["delta"]["totals"]["processed"], 10)
        updated = self.handoff.read_text()
        self.assertNotIn("已過期", updated)
        self.assertEqual(updated.count(report.END), 1)
        self.assertTrue(updated.endswith(self.history))

    def test_image_digest_counts_and_failed_middle_image(self):
        stages = ("reference", "mtk_play", "mtk_live", "pvr_play")
        hashes = {stage: ["a" * 64, "b" * 64, "c" * 64] for stage in stages}
        self.typed.update(images=3, image_sha256=hashes)
        self.save(self.gl, self.gl_rows)
        self.assertIn("GLES 雙向 3 張", report.update(self.root, self.root))
        hashes["pvr_play"][1] = "0" * 64
        self.save(self.gl, self.gl_rows)
        with self.assertRaisesRegex(ValueError, "unverified GLES image"):
            report.update(self.root, self.root, write=True)
        self.assertFalse(self.path.exists())

    def test_bda_placement_requires_verified_layout_and_exact_readbacks(self):
        state = self.state["workers"]["vk_cross"]
        state["families"]["binding_model"] = state["families"].pop("api")
        data = report.batch(self.vk)
        for row in data["rows"]:
            row["case"] = row["case"].replace(".api.", ".binding_model.")
        row = data["rows"][1]
        row.update(case=report.BDA_PREFIX + "misc.copy_struct", pvr_memory_tracking="page_guard")
        path = self.vk.parents[1] / "binding_model/00000000.json.gz"
        self.save(path, data)
        with self.assertRaisesRegex(ValueError, "unverified BDA"):
            report.checked_report(self.root)
        row["bda_placement"] = dict(allocations=1, queries=1, layout_sha256="b" * 64)
        self.save(path, data)
        r = report.checked_report(self.root)
        self.assertEqual(r["verified_outputs"]["Vulkan_bda_placement_cases"], 1)
        self.assertIn("裝置位址配置", report.render(r))
        row["mtk_to_pvr"]["replay_sha256"] = "c" * 64
        self.save(path, data)
        with self.assertRaisesRegex(ValueError, "unverified Vulkan pass"):
            report.checked_report(self.root)

    def test_bad_match_cannot_be_published(self):
        self.typed["mtk_play_sha256"] = "b" * 64
        self.save(self.gl, self.gl_rows)
        with self.assertRaisesRegex(ValueError, "unverified GLES"):
            report.update(self.root, self.root, write=True)
        self.assertFalse(self.path.exists())

    @patch("deqp_report.time.sleep")
    def test_retry_if_journal_ahead_of_summary(self, sleep):
        vk = self.state["workers"]["vk_cross"]["families"]["api"]
        vk["checked"] = 2
        sleep.side_effect = lambda seconds: vk.update(checked=3)
        report.checked_report(self.root)
        self.assertEqual(self.snapshot.call_count, 2)

    def test_vendor_playback_failure_needs_matching_self_control(self):
        data = report.batch(self.vk)
        error = " exit 1 PVRCarbon|ERROR: Failed to play vkGetMemoryFdKHR (Frame 0 Call 60): 'Unimplemented'"
        data["rows"][0].update(
            case="dEQP-VK.api.external.memory.opaque_fd.dedicated.host_visible.dup", readbacks=2,
            pvr_to_mtk=self.vendor["mtk_to_pvr"],
            mtk_to_pvr=dict(match=False, error="pvrplay" + error, capture_sha256=self.vendor["native_sha256"]),
            vendor_self=dict(match=False, error="pvrself" + error, batch_size=1))
        self.state["workers"]["vk_cross"]["directions"] = {"pvr_to_mtk": {"pass": 2}, "mtk_to_pvr": {"pass": 1}}
        self.save(self.vk, data)
        result = report.checked_report(self.root)
        self.assertFalse(result["vendor_recording_failures"])
        self.assertEqual(len(result["vendor_playback_failures"]), 1)
        self.assertEqual(len(result["unresolved"]), 1)
        del data["rows"][0]["vendor_self"]
        self.save(self.vk, data)
        result = report.checked_report(self.root)
        self.assertFalse(result["vendor_playback_failures"])
        self.assertEqual(len(result["unresolved"]), 2)

    def test_unverified_reverse_playback_is_an_issue(self):
        self.vendor["mtk_to_pvr"]["replay_sha256"] = "b" * 64
        rows = report.batch(self.vk)
        rows["rows"][0] = self.vendor
        self.save(self.vk, rows)
        data = report.checked_report(self.root)
        self.assertFalse(data["vendor_recording_failures"])
        self.assertEqual(len(data["unresolved"]), 2)


class NativeCrashReportTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.evidence = {
            name: dict(case=name, driver_sha256=vk_all.LVP_SHA256, stack=vk_all.LVP_QUERY_STACK,
                       signal="SIGSEGV", termination="Crash", qpa_sha256=str(i + 1) * 64)
            for i, name in enumerate(sorted(vk_all.LARGE_STRIDE_CASES))
        }
        # Only the clean Pass belongs in the pending cross queue.
        self.group = dict(workloads=6, entered=6, completed=2, unentered=0,
                          native={"Pass": 1, "Fail": 1, "Interrupted": 1, "SlowTimeout": 1, "DriverCrash": 2})
        empty_vk = dict(workloads=0, entered=0, completed=0, unentered=0, native={})
        empty_gl = dict(catalog=0, resolved=0, complete_qpa=0, pending=0, statuses={})
        self.sources = {
            "vk": dict(catalogue=6, excluded={}, all=self.group, compute=empty_vk, cs_by_name=empty_vk,
                       driver_crashes=self.evidence),
            "gles": dict(installed=0, excluded={}, total=empty_gl, compute=empty_gl, awaiting_retry=0),
            "vk_cross": dict(checked=0, native_pass=1, pending=1, status={}, current=None, cs_by_name={},
                             families={"compute": dict(status={}, checked=0)}, vendor_binary_diagnostic_cases={},
                             directions=dict(pvr_to_mtk={}, mtk_to_pvr={})),
            "gles_cross": dict(attempted=0, native_pass=0, pending=0, driver_timing=[],
                               results=dict(total=dict(cross={}, reference={}, pvr_record={}, mtk_record={},
                                                       pvr_to_mtk_result={}, mtk_to_pvr_result={}))),
        }

    def publish(self):
        for key, source in self.sources.items():
            path = self.root / progress.FILES[key]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(source, updated_utc="2026-12-21T22:08:02Z")))

    def test_driver_crashes_are_separate_from_incomplete_and_completed_cases(self):
        self.publish()
        data = report.checked_report(self.root)
        self.assertEqual(data["native_driver_crashes"], self.evidence)
        self.assertEqual(data["apis"]["GLES"]["native"]["driver_crash"], 0)
        for section in (data["apis"]["Vulkan"], data["totals"]):
            native = section["native"]
            self.assertEqual(native["processed"], 6)
            self.assertEqual(native["complete_qpa"], 2)
            self.assertEqual(native["driver_crash"], 2)
            for key in ("pass", "fail", "other", "slow_skipped"):
                self.assertEqual(native[key], 1)
            self.assertEqual(section["cross"]["pending_native_pass"], 1)
        self.assertIn("原生驅動崩潰", progress.markdown(progress.snapshot(self.root)))
        for section in [*data["apis"].values(), data["totals"]]:
            del section["native"]["driver_crash"]
        current = report.checked_report(self.root, data)
        self.assertEqual(current["delta"]["totals"]["driver_crash"], 2)
        self.assertIn("原生驅動崩潰 +2 例", report.render(current))
        self.assertEqual(report.delta(current, current)["apis"]["Vulkan"]["driver_crash"], 0)

    def test_unverified_driver_crash_cannot_enter_a_report(self):
        self.group["completed"] = 4
        self.publish()
        with self.assertRaisesRegex(ValueError, "native counters"):
            report.checked_report(self.root)
        self.group["completed"] = 2
        for bad in ({}, {k: dict(v, signal="SIGBUS") for k, v in self.evidence.items()}):
            self.sources["vk"]["driver_crashes"] = bad
            self.publish()
            with self.assertRaises(ValueError):
                report.checked_report(self.root)
