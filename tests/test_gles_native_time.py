"""Native GLES skips only a timed-out Mesa draw and retains the raw QPA status."""

import csv
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gles_all


class NativeDrawTimeout(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.args = SimpleNamespace(
            suite=Path(tmp.name) / "suite", out=Path(tmp.name),
            timeout=180, batch=64, stop_after=None,
        )
        self.names = ["dEQP-GLES3.functional.fbo." + n for n in ("before", "active", "after")]
        self.groups = {"dEQP-GLES3.functional.fbo": self.names}

    def simulate(self, statuses, cause="", expired=None):
        def run(cmd, work, env, timeout, names):
            self.assertIn("--deqp-log-flush=enable", cmd)
            self.assertEqual(timeout, self.args.timeout)
            self.assertEqual((work / "run.list").read_text().splitlines(), names)
            text = f'#sessionInfo releaseName {gles_all.REV}\n#sessionInfo renderer "llvmpipe"\n'
            for name, status in zip(names, statuses):
                text += f"#beginTestCaseResult {name}\n"
                if status is None:
                    break
                # A test may contain many short draws or expensive setup.
                text += '<Number Name="TestDuration" Unit="us">12000000</Number>\n'
                text += f'<Result StatusCode="{status}">{status}</Result>\n#endTestCaseResult\n'
            if not cause:
                text += "#endSession\n"
            (work / "run.qpa").write_text(text)
            if expired:
                (work / "draw-timeout.json").write_text(
                    json.dumps({"case": expired, "call": 17, "elapsed_ns": 5_000_000_001})
                )
            return cause, expired
        return patch("case_time.run_timed", side_effect=run)

    def test_long_qpa_duration_alone_never_skips(self):
        with self.simulate(["Pass", "Fail", "NotSupported"]):
            batch = gles_all.probe(self.args, self.names, False)
        self.assertEqual([r[1] for r in batch["rows"]], ["Pass", "Fail", "NotSupported"])

    @patch.object(gles_all, "paused", return_value=False)
    def test_resume_after_one_draw_timeout(self, _):
        before, active, after = self.names
        journal = gles_all.Journal(self.args, self.groups, {})
        self.args.stop_after = 1
        with self.simulate(["Pass", None], "draw timeout", active):
            journal.run(self.groups)
        first = json.loads(journal.summary.read_text())["total"]
        self.assertEqual(first["statuses"], {"Pass": 1, "SlowTimeout": 1})
        self.assertEqual((first["complete_qpa"], first["pending"]), (1, 1))
        self.assertFalse(journal.retry)

        self.args.stop_after = None
        resumed = gles_all.Journal(self.args, self.groups, {})
        with self.simulate(["Pass"]) as run:
            resumed.run(self.groups)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[4], [after])
        with gzip.open(resumed.passes, "rt") as f:
            self.assertEqual(f.read().splitlines(), [before, after])
        with gzip.open(resumed.results, "rt") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["name"] for r in rows], self.names)
        self.assertEqual([r["native"] for r in rows], ["Pass", "SlowTimeout", "Pass"])
        self.assertEqual([r["qpa"] for r in rows], ["Pass", "Interrupted", "Pass"])
        self.assertIn("5000000001 ns", rows[1]["reason"])
        total = json.loads(resumed.summary.read_text())["total"]
        self.assertEqual((total["resolved"], total["complete_qpa"], total["pending"]), (3, 2, 0))

    def test_batch_deadline_still_requires_retry(self):
        with self.simulate(["Pass", None], "timeout"):
            batch = gles_all.probe(self.args, self.names, False)
        self.assertEqual([r[1] for r in batch["rows"]],
                         ["PassAbnormalExit", "Interrupted", "NotReached"])
        journal = gles_all.Journal(self.args, self.groups, {})
        journal.append(batch)
        self.assertEqual(journal.retry, set(self.names[:2]))
        self.assertFalse(journal.seen)

    @patch.object(gles_all, "paused", return_value=False)
    def test_copy_surface_retry_preserves_old_batches_and_pass_order(self, _):
        prefix = "dEQP-GLES31.functional.copy_image"
        plain, compressed, mixed = names = [prefix + "." + group + ".case"
                                            for group in ("non_compressed", "compressed", "mixed")]
        groups = {prefix: names}
        job = gles_all.Journal(self.args, groups, {})
        with self.simulate(["Pass"]):
            job.append(gles_all.probe(self.args, [plain], False))
        for retry in (False, True):
            job.append(dict(seconds=180, retry=retry, exit="timeout",
                            rows=[[compressed, "Interrupted", "Interrupted", "timeout"]]))
        original = {p: p.read_bytes() for p in job.batch_dir.glob("*.gz")}
        resumed = gles_all.Journal(self.args, groups, {})
        self.assertEqual(resumed.retry, {compressed})
        with self.simulate(["Pass"]) as run:
            resumed.run(groups)
        self.assertEqual([c.args[4] for c in run.call_args_list], [[compressed], [mixed]])
        for call in run.call_args_list:
            self.assertIn("--deqp-surface-height=160", call.args[0])
            self.assertNotIn("--deqp-surface-height=90", call.args[0])
        for path, raw in original.items():
            self.assertEqual(path.read_bytes(), raw)
        rebuilt = gles_all.Journal(self.args, groups, {})
        with gzip.open(rebuilt.passes, "rt") as f:
            self.assertEqual(f.read().splitlines(), names)
        with gzip.open(rebuilt.results, "rt") as f:
            self.assertEqual([r["attempt"] for r in csv.DictReader(f)], ["1", "3", "1"])
        self.assertFalse(rebuilt.retry)

    @patch.object(gles_all, "paused", return_value=False)
    def test_copy_surface_splits_batches_and_does_not_retry_forever(self, _):
        prefix = "dEQP-GLES31.functional.copy_image."
        plain, compressed = prefix + "non_compressed.a", prefix + "compressed.b"
        groups = {prefix: [plain, compressed]}
        job = gles_all.Journal(self.args, groups, {})
        self.args.stop_after = 1
        with self.simulate(["Pass"]) as run:
            job.run(groups)
        self.assertEqual(run.call_args.args[4], [plain])
        self.assertIn("--deqp-surface-height=90", run.call_args.args[0])
        self.args.stop_after = 4
        with self.simulate([None], "timeout") as run:
            job.run(groups)
        self.assertEqual(run.call_count, 2)
        rebuilt = gles_all.Journal(self.args, groups, {})
        self.assertFalse(rebuilt.retry)
        self.assertEqual(rebuilt.counts["total"], {"Pass": 1, "Interrupted": 1})

    def test_astc_copy_display_depends_on_which_side_is_a_cube(self):
        prefix = "dEQP-GLES31.functional.copy_image."
        mixed = prefix + "mixed.viewclass_128_bits_mixed."
        compressed = prefix + "compressed.viewclass_astc_12x10_rgba."
        for fmt in ("rgba_astc_12x10_khr", "srgb8_alpha8_astc_12x10_khr"):
            src = mixed + fmt + "_rgba32f."
            dst = mixed + "rgba32ui_" + fmt + "."
            both = compressed + fmt + "_" + fmt + "."
            for name in (src + "cubemap_to_texture2d", dst + "texture3d_to_cubemap",
                         both + "cubemap_to_cubemap", both + "texture2d_array_to_cubemap"):
                self.assertEqual(gles_all.case_display(name), gles_all.ASTC_CUBE_DISPLAY)
            for name in (src + "texture2d_to_cubemap", dst + "cubemap_to_texture3d",
                         both + "texture2d_to_texture3d", src.replace("12x10", "12x12") + "cubemap_to_cubemap"):
                self.assertEqual(gles_all.case_display(name), gles_all.COPY_DISPLAY)

    @patch.object(gles_all, "paused", return_value=False)
    def test_only_retry_astc_cube_sigfpe_from_smaller_surface(self, _):
        prefix = "dEQP-GLES31.functional.copy_image.mixed.viewclass_128_bits_mixed."
        cube = prefix + "rgba32f_rgba_astc_12x10_khr.texture2d_to_cubemap"
        other = prefix + "rgba32f_rgba_astc_12x10_khr.cubemap_to_texture2d"
        groups = {prefix: [cube, other]}
        job = gles_all.Journal(self.args, groups, {})
        for name in (cube, other):
            for retry in (False, True):
                job.append(dict(seconds=0.2, retry=retry, exit="exit -8", display=gles_all.COPY_DISPLAY,
                                rows=[[name, "Interrupted", "Interrupted", "exit -8"]]))
        resumed = gles_all.Journal(self.args, groups, {})
        self.assertEqual(resumed.retry, {cube})
        self.args.stop_after = 6
        with self.simulate([None], "exit -8") as run:
            resumed.run(groups)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[4], [cube])
        for dimension in ("width", "height"):
            self.assertIn(f"--deqp-surface-{dimension}=192", run.call_args.args[0])
        rebuilt = gles_all.Journal(self.args, groups, {})
        self.assertFalse(rebuilt.retry)
        self.assertEqual(rebuilt.counts["total"], {"Interrupted": 2})
        with gzip.open(rebuilt.results, "rt") as f:
            self.assertEqual([(r["name"], r["attempt"]) for r in csv.DictReader(f)],
                             [(other, "2"), (cube, "3")])

    @patch.object(gles_all, "paused", return_value=False)
    def test_resource_error_retries_only_affected_case_after_restart(self, _):
        before, active, after = self.names
        job = gles_all.Journal(self.args, self.groups, {})
        with self.simulate(["Pass", "ResourceError", "Pass"]):
            job.append(gles_all.probe(self.args, self.names, False))
        self.assertEqual(job.retry, {active})
        first = (job.batch_dir / "00000001.json.gz").read_bytes()
        resumed = gles_all.Journal(self.args, self.groups, {})
        with self.simulate(["Pass"]) as run:
            resumed.run(self.groups)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[4], [active])
        self.assertEqual((job.batch_dir / "00000001.json.gz").read_bytes(), first)
        with gzip.open(resumed.passes, "rt") as f:
            self.assertEqual(f.read().splitlines(), [before, after, active])
        with gzip.open(resumed.results, "rt") as f:
            self.assertEqual([r["attempt"] for r in csv.DictReader(f)], ["1", "1", "2"])
        self.assertEqual(gles_all.Journal(self.args, self.groups, {}).counts["total"], {"Pass": 3})

    def test_repeated_resource_error_stays_visible(self):
        job = gles_all.Journal(self.args, self.groups, {})
        for retry in (False, True):
            with self.simulate(["ResourceError"], "exit 1"):
                job.append(gles_all.probe(self.args, self.names[:1], retry))
        resumed = gles_all.Journal(self.args, self.groups, {})
        self.assertFalse(resumed.retry)
        self.assertEqual(resumed.counts["total"], {"ResourceError": 1})
        with gzip.open(resumed.passes, "rt") as f:
            self.assertEqual(f.read(), "")

    def test_completed_case_is_never_reclassified_after_timeout_race(self):
        with self.simulate(["Pass"], "draw timeout", self.names[0]):
            with self.assertRaises(ValueError):
                gles_all.probe(self.args, self.names, False)


if __name__ == "__main__":
    unittest.main()
