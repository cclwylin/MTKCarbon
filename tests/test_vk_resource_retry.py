"""Isolated replacement of a native Vulkan ResourceError checkpoint."""
import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import vk_all
from vk_all_cross import clean_rows


class ResourceRetryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.names = [f"dEQP-VK.compute.case{i}" for i in range(5)]
        self.args = SimpleNamespace(out=self.work, index=self.work, data=self.work,
                                    deqp="deqp-vk", timeout=300, batch=32,
                                    retry_incomplete=False, retry_resource=self.names[1])
        stats = dict(workloads=5, workloads_cs_by_name=5, excluded={})
        self.info = {"families": {"compute": stats}, "counts": {"compute": 5}}
        (self.work / "compute.gz").write_bytes(gzip.compress("\n".join(self.names).encode()))
        self.path = self.work / "batches/compute/00000000.json.gz"
        self.path.parent.mkdir(parents=True)
        statuses = ["Fail", "ResourceError", "SlowTimeout", "ResourceError"]
        self.rows = [[i, self.names[i], status, "old"] for i, status in enumerate(statuses)]
        vk_all.atomic(self.path, dict(rows=self.rows, retries=[{"index": 0}], submitted=4,
                                     seconds=8.0, cause="exit 1"))
        self.summary = self.work / "progress.json"
        self.summary.write_text("untouched")
        self.original = self.path.read_bytes()

    def check_retry(self, status):
        saved = json.loads(gzip.decompress(self.path.read_bytes()))
        self.assertEqual(saved["rows"][:1] + saved["rows"][2:], self.rows[:1] + self.rows[2:])
        self.assertEqual(saved["rows"][1][:3], [1, self.names[1], status])
        self.assertEqual(saved["retries"][0], {"index": 0})
        self.assertEqual(saved["retries"][1]["previous"], self.rows[1])
        self.assertEqual(saved["cause"], "exit 1")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        progress = json.loads(self.summary.read_text())
        self.assertEqual(progress["current"], "compute")
        for key in ("all", "compute", "cs_by_name"):
            counts = progress[key]
            self.assertEqual((counts["entered"], counts["unentered"]), (4, 1))
            self.assertEqual(counts["completed"], 3 if status == "Pass" else 2)
            self.assertEqual(counts["native"]["ResourceError"], 1)
            self.assertEqual(counts["native"]["SlowTimeout"], 1 if status == "Pass" else 2)
        expected = {1: self.names[1]} if status == "Pass" else {}
        self.assertEqual(clean_rows(self.path, "compute", 5), expected)

    @patch("vk_all.probe")
    def test_only_exact_row_is_retried_even_without_pause(self, probe):
        probe.return_value = dict(rows=[[1, self.names[1], "Pass", ""]], cause="", seconds=9)
        vk_all.run(self.args, self.info)
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[1], [(1, self.names[1])])
        self.check_retry("Pass")

    def test_confirmed_direct_draw_timeout_is_kept_and_skipped(self):
        def timed(cmd, work, env, timeout, names, **kwargs):
            self.assertIn("--as=4294967296", cmd)
            (work / "run.qpa").write_text(
                f"#sessionInfo releaseName {vk_all.REV}\n#beginTestCaseResult {names[0]}\n")
            (work / "draw-timeout.json").write_text(json.dumps(
                dict(case=names[0], call=8, elapsed_ns=5_000_000_001)))
            return "draw timeout", names[0]

        with patch("vk_all.run_timed", timed):
            vk_all.run(self.args, self.info)
        self.check_retry("SlowTimeout")
        saved = json.loads(gzip.decompress(self.path.read_bytes()))
        self.assertIn("call 8, 5000000001 ns", saved["rows"][1][3])

    @patch("vk_all.probe")
    def test_other_outcomes_and_wrong_selectors_leave_checkpoints_untouched(self, probe):
        for cause, status, index in [("", "Fail", 1), ("exit 1", "Pass", 1), ("", "Pass", 0),
                                     ("timeout", "Interrupted", 1), ("timeout", "SlowTimeout", 1),
                                     ("", "ResourceError", 1)]:
            probe.return_value = dict(rows=[[index, self.names[index], status, ""]], cause=cause, seconds=3)
            with self.subTest(cause=cause, status=status, index=index), self.assertRaises(ValueError):
                vk_all.run(self.args, self.info)
        probe.reset_mock()
        for index in (0, 2, 4):
            self.args.retry_resource = self.names[index]
            with self.assertRaises(ValueError):
                vk_all.run(self.args, self.info)
        probe.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.summary.read_text(), "untouched")

    @patch("vk_all.probe")
    def test_bad_or_duplicate_later_checkpoint_aborts_before_probe(self, probe):
        path = self.path.with_name("00000004.json.gz")
        vk_all.atomic(path, dict(rows=[[4, self.names[1], "ResourceError", "old"]]))
        with self.assertRaisesRegex(ValueError, "checkpoint mismatch"):
            vk_all.run(self.args, self.info)
        self.names[4] = self.names[1]
        (self.work / "compute.gz").write_bytes(gzip.compress("\n".join(self.names).encode()))
        with self.assertRaisesRegex(ValueError, "unique ResourceError"):
            vk_all.run(self.args, self.info)
        probe.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.summary.read_text(), "untouched")
