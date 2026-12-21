"""Require a terminal CTS crash report from the exact lavapipe build and case."""

import gzip
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import vk_all
from vk_all_cross import clean_rows


class DriverCrashTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.cases = sorted(vk_all.LARGE_STRIDE_CASES)
        self.control = self.cases[0].removesuffix("_large_stride_0")
        self.args = SimpleNamespace(out=self.work, index=self.work, data=self.work, deqp="deqp-vk",
                                    timeout=20, batch=256, retry_incomplete=False)
        self.driver = self.work / "libvulkan_lvp.so"
        self.driver.write_bytes(b"test Vulkan driver")
        build = patch.object(vk_all, "LVP_SHA256", vk_all.digest(self.driver))
        build.start()
        self.addCleanup(build.stop)
        self.pause = self.work / "pause"
        env = patch.dict(os.environ, MTK_DEQP_PAUSE=str(self.pause))
        env.start()
        self.addCleanup(env.stop)

    def qpa(self, name):
        stack = "".join(f"<Text>frame : {self.driver}(+{ip})</Text>\n"
                        for ip in vk_all.LVP_QUERY_STACK)
        return (f'#sessionInfo releaseName {vk_all.REV}\n'
                '#sessionInfo commandLineParameters "--deqp-crashhandler=enable"\n'
                f'#beginTestCaseResult {name}\n<TestCaseResult CasePath="{name}">\n'
                '<Text>Segmentation fault: &apos;SIGSEGV&apos;</Text>\n'
                f'{stack}#terminateTestCaseResult Crash\n')

    def test_evidence_must_match_signal_driver_stack_case_and_termination(self):
        qpa = self.work / "run.qpa"
        name = self.cases[0]
        original = self.qpa(name)
        for text in (original.replace("Crash", "Timeout"), original.replace("SIGSEGV", "SIGBUS"),
                     original.replace(vk_all.LVP_QUERY_STACK[0], "0x1"), self.qpa(self.cases[1]),
                     original.replace("--deqp-crashhandler=enable", ""), original * 2,
                     original.replace("libvulkan_lvp", "deqp-vk"), original + "#endTestCaseResult"):
            qpa.write_text(text)
            self.assertIsNone(vk_all.query_crash(name, "exit -9", qpa))
        qpa.write_text(self.qpa(self.control))
        self.assertIsNone(vk_all.query_crash(self.control, "exit -9", qpa))
        qpa.write_text(original)
        for cause in ("timeout", "exit -11", "draw timeout", ""):
            self.assertIsNone(vk_all.query_crash(name, cause, qpa))
        proof = vk_all.query_crash(name, "exit -9", qpa)
        vk_all.validate_driver_crashes({name: proof}, 1)
        for wrong in ({}, {self.cases[1]: proof}, {name: dict(proof, qpa_sha256="")},
                      {name: dict(proof, stack=[])}, {name: dict(proof, driver_sha256="a" * 64)}):
            with self.assertRaises(ValueError):
                vk_all.validate_driver_crashes(wrong, 1)
        self.driver.write_bytes(b"different build")
        self.assertIsNone(vk_all.query_crash(name, "exit -9", qpa))

    @patch("builtins.print")
    def test_retry_preserves_prefix_and_resume_runs_second_case_once(self, _):
        names = [self.control, *self.cases]
        info = {"families": {}, "counts": {}}
        for group, cases in (("compute", []), ("pipeline", names)):
            info["families"][group] = dict(workloads=len(cases), workloads_cs_by_name=0, excluded={})
            info["counts"][group] = len(cases)
            (self.work / (group + ".gz")).write_bytes(gzip.compress("\n".join(cases).encode()))
        self.assertEqual(vk_all.batch_length(list(enumerate(names))), 1)
        self.assertEqual(vk_all.batch_length(list(enumerate(self.cases))), 1)
        self.assertEqual(vk_all.batch_length(list(enumerate(names)), cross=True), 3)
        path = self.work / "batches/pipeline/00000000.json.gz"
        path.parent.mkdir(parents=True)
        prior = [0, self.control, "Pass", ""]
        interrupted = [1, self.cases[0], "Interrupted", "exit -11"]
        vk_all.atomic(path, dict(rows=[prior, interrupted], cause="exit -11"))
        self.pause.touch()
        seen = []

        def timed(cmd, work, env, timeout, selected, **options):
            self.assertIn("--deqp-crashhandler=enable", cmd)
            self.assertIsNone(options["qpa_bounds"])
            self.assertEqual(len(selected), 1)
            seen.extend(selected)
            (work / "run.qpa").write_text(self.qpa(selected[0]))
            return "exit -9", None

        with patch.object(vk_all, "run_timed", timed):
            self.args.retry_incomplete = True
            vk_all.run(self.args, info)
            self.assertEqual(seen, self.cases[:1])
            batch = json.loads(gzip.decompress(path.read_bytes()))
            self.assertEqual(batch["rows"][0], prior)
            self.assertEqual(batch["retries"][0]["previous"], interrupted)
            self.assertEqual(clean_rows(path, "pipeline", 3), {0: self.control})
            self.pause.unlink()
            self.args.retry_incomplete = False
            vk_all.run(self.args, info)
            vk_all.run(self.args, info)
            self.assertEqual(seen, self.cases)
            report = json.loads((self.work / "progress.json").read_text())
            self.assertEqual(report["all"]["completed"], 1)
            self.assertEqual(report["all"]["native"], {"Pass": 1, "DriverCrash": 2})
            self.assertEqual(set(report["driver_crashes"]), set(self.cases))
            next((self.work / "crashes").glob("*.qpa")).write_text("damaged")
            with self.assertRaisesRegex(ValueError, "QPA mismatch"):
                vk_all.run(self.args, info)
