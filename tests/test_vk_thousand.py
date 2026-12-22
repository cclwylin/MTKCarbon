"""Exercise thousand-case Vulkan captures with real journals and simulated probes."""
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import vk_all_cross as cross
from repair_status import current_family, current_verdict
from vk_all import atomic


RANDOM = "dEQP-VK.binding_model.descriptorset_random.sets4.runtimesize."
PLAYER = Path(__file__).resolve().parents[1] / "native/mtk-full"


@unittest.skipUnless(PLAYER.is_file(), "build native/mtk-full first")
class ReplayBudgetTests(unittest.TestCase):
    def test_batch_option_is_bounded_and_exclusive(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing"
            for n in ("0", "1", "-2", "1001", "1000x"):
                self.assertEqual(subprocess.run([PLAYER, path, path, "--deqp-batch", n]).returncode, 2)
            for options in (["--offscreen", "--deqp-batch", "1000"],
                            ["--dump-mapping", "500001", "1", "output"]):
                self.assertEqual(subprocess.run([PLAYER, path, path, *options]).returncode, 2)

    @unittest.skipUnless("lvp" in os.getenv("VK_DRIVER_FILES", os.getenv("VK_ICD_FILENAMES", "")),
                         "requires the lavapipe ICD")
    def test_large_offscreen_capture(self):
        with TemporaryDirectory() as tmp:
            calls, data = Path(tmp) / "calls", Path(tmp) / "data"
            data.touch()

            def replay(count, *options):
                # Repeated fixed-size physical device queries have no side effects.
                with calls.open("wb") as f:
                    f.write(struct.pack("<QQI", 1, 2, 1 << 22))
                    f.write(struct.pack("<I32x", 0x04000009) * (count - 1))
                    f.write(struct.pack("<IQQ", 0x04000001, 1, 0))  # vkDestroyInstance
                return subprocess.run([PLAYER, calls, data, *options], capture_output=True, text=True)

            self.assertEqual(replay(500000, "--offscreen").returncode, 0)
            self.assertIn("excessive call count", replay(500001, "--offscreen").stderr)
            self.assertIn("excessive call count", replay(500001, "--deqp-batch", "2").stderr)
            self.assertEqual(replay(500001, "--deqp-batch", "1000").returncode, 0)
            self.assertIn("excessive call count", replay(1024001, "--deqp-batch", "1000").stderr)


def case(i):
    return RANDOM + f"noiub.nouab.frag.noia.{i}"


def result(name, *, inline=False, mismatch=False):
    digest = sha256(name.encode()).hexdigest()
    row = dict(case=name, native="Pass", observer="observer", native_sha256=digest, readbacks=3)
    if inline:
        row.update(status="mtk_only", vendor_unimplemented="vkUpdateDescriptorSetWithTemplate",
                   inline_template=True, mtk_capture_sha256=digest,
                   mtk_self=dict(match=True, batch_size=1, replay_sha256=digest))
    else:
        row["status"] = "failed" if mismatch else "pass"
        for direction in cross.DIRECTIONS:
            row[direction] = dict(match=True, capture_sha256=digest, replay_sha256=digest)
        if mismatch:
            row["mtk_to_pvr"].update(match=False, replay_sha256="0" * 64)
    return row


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()))["rows"]


class ThousandCaseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.marker = root / "repair-request.json"
        self.args = SimpleNamespace(native=root / "native", out=root / "out", batch=1000, jobs=4,
                                    retry_batch=1, retry_only=False, retry_errors=False, retry_prefix="",
                                    retry_mismatches=False, mtk_only_unimplemented=True, follow=False,
                                    timeout=360)
        (self.args.out / "work").mkdir(parents=True)
        self.counts = {"compute": 0}
        self.passes = {"compute": 0}
        self.calls = []

    def checkpoint(self, names, group="binding_model", statuses=None):
        start = self.counts.get(group, 0)
        rows = [[i, name, (statuses or {}).get(name, "Pass"), ""] for i, name in enumerate(names, start)]
        self.counts[group] = start + len(rows)
        self.passes[group] = self.passes.get(group, 0) + sum(r[2] == "Pass" for r in rows)
        path = Path("batches") / group / f"{start:08d}.json.gz"
        (self.args.native / path).parent.mkdir(parents=True, exist_ok=True)
        atomic(self.args.native / path, dict(rows=rows))
        return self.args.out / path

    def execute(self, outcomes):
        args = self.args
        manifest = dict(families=list(self.counts), counts=self.counts)
        families = {g: dict(native=dict(Pass=n)) for g, n in self.passes.items()}
        atomic(args.native / "progress.json", dict(all=dict(native=dict(Pass=sum(self.passes.values()))),
                                                  families=families, current=None,
                                                  batches=len(list(args.native.glob("batches/*/*.json.gz")))))
        original = {p: p.read_bytes() for p in args.native.rglob("*") if p.is_file()}

        def probe(args, names, amber, allowance, **kwargs):
            self.assertFalse(amber)
            self.calls.append(list(names))
            return outcomes(names)

        with patch.dict(os.environ, MTK_DEQP_PAUSE=str(self.marker)), patch.object(cross, "probe", probe), \
                patch.object(cross.shutil, "disk_usage", return_value=SimpleNamespace(free=8 << 30)), \
                patch.object(cross, "print", create=True):
            cross.run(args, manifest, pool=None)
        self.assertEqual({p: p.read_bytes() for p in args.native.rglob("*") if p.is_file()}, original)
        return json.loads((args.out / "progress.json").read_text())

    def test_one_capture_crosses_five_checkpoints_and_publishes_by_original_index(self):
        ordinary = [case(i) for i in range(1000)]
        tail = [case(1000)]
        inline = RANDOM + "iublimithigh.nouab.frag.noia.1"
        template = RANDOM + "iublimitlow.nouab.comp.noia.2"
        old = dict(result(case(1001)), index=0, original=True)
        skip = {case(1002): "SlowTimeout", case(1003): "NotSupported", case(1004): "Fail"}
        paths = []
        for i in range(5):
            names = ordinary[i * 200:(i + 1) * 200]
            if i == 0:
                names.insert(0, old["case"])
            if i == 2:
                names[50:50] = [inline, *skip, template]
            if i == 4:
                names.extend(tail)
            paths.append(self.checkpoint(names, statuses=skip))
        paths[0].parent.mkdir(parents=True)
        atomic(paths[0], dict(group="binding_model", rows=[old]))
        other = ["dEQP-VK.api.copy_and_blit.core.basic.sample"]
        other_path = self.checkpoint(other, "api")

        def outcomes(names):
            # A candidate with no decoded inline payload still needs both directions.
            return [result(n, inline=n == inline) for n in names]

        summary = self.execute(outcomes)
        self.assertCountEqual([len(b) for b in self.calls], [1000, 1, 1, 1, 1])
        self.assertCountEqual(self.calls, [ordinary, tail, [inline], [template], other])
        self.assertEqual(summary["checked"], 1005)
        self.assertEqual(summary["status"], {"pass": 1004, "mtk_only": 1})
        for group in ("binding_model", "api"):
            self.assertTrue(current_family(self.args.out, summary["families"][group], group)["ready"])
        self.assertEqual(read(paths[0])[0], old)
        for path in [*paths, other_path]:
            native = read(self.args.native / path.relative_to(self.args.out))
            saved = read(path)
            self.assertEqual([(r["index"], r["case"]) for r in saved],
                             [(i, n) for i, n, status, _ in native if status == "Pass"])
            for row in saved:
                self.assertEqual(current_verdict(row), "mtk_only" if row["case"] == inline else "both")
        self.assertFalse(self.marker.exists())
        self.calls.clear()
        self.assertEqual(self.execute(self.fail)["checked"], 1005)
        self.assertEqual(self.calls, [])

    def test_only_the_mismatched_case_is_rechecked(self):
        names = [case(i) for i in range(8)]
        path = self.checkpoint(names)

        def outcomes(batch):
            return [result(n, mismatch=len(batch) > 1 and n == names[3]) for n in batch]

        summary = self.execute(outcomes)
        self.assertEqual(self.calls, [names, names[3:4]])
        self.assertEqual(summary["status"], {"pass": 8})
        self.assertEqual([current_verdict(r) for r in read(path)], ["both"] * 8)
        self.assertFalse(self.marker.exists())

    def test_pass_labels_do_not_replace_either_direction_and_empty_reads_stay_separate(self):
        names = [case(i) for i in range(5)]
        path = self.checkpoint(names)

        def outcomes(batch):
            rows = [result(n) for n in batch]
            if batch == names:
                rows[1]["pvr_to_mtk"]["capture_sha256"] = "0" * 64
                rows[2] = dict(case=names[2], native="Pass", status="no_readback")
                rows[3]["mtk_to_pvr"]["replay_sha256"] = "0" * 64
            return rows

        summary = self.execute(outcomes)
        self.assertEqual(self.calls, [names, [names[1]], [names[3]]])
        self.assertEqual(summary["status"], {"pass": 4, "no_readback": 1})
        self.assertEqual(read(path)[2]["status"], "no_readback")
        self.assertTrue(current_family(self.args.out, summary["families"]["binding_model"], "binding_model")["ready"])

    def test_unattributed_batch_error_retries_halves(self):
        names = [case(i) for i in range(8)]
        path = self.checkpoint(names)

        def outcomes(batch):
            if batch == names:
                return [dict(case=n, status="native_error", error="incomplete native log") for n in batch]
            return [result(n) for n in batch]

        summary = self.execute(outcomes)
        self.assertEqual(self.calls, [names, names[:4], names[4:]])
        self.assertEqual(summary["status"], {"pass": 8})
        self.assertEqual([r["case"] for r in read(path)], names)
        self.assertFalse(self.marker.exists())

    def test_persistent_singleton_mismatch_pauses_then_resumes_after_repair(self):
        names = [case(i) for i in range(8)]
        path = self.checkpoint(names)
        bad = names[3]
        self.execute(lambda batch: [result(n, mismatch=n == bad) for n in batch])
        self.assertEqual(self.calls, [names, [bad]])
        self.assertEqual(json.loads(self.marker.read_text())["case"], bad)
        rows = read(path)
        errors = [r for r in rows if current_verdict(r) != "both"]
        self.assertEqual([(r["case"], r["status"]) for r in errors], [(bad, "mismatch")])

        self.args.retry_only = self.args.retry_mismatches = True
        self.calls.clear()
        self.execute(lambda batch: [result(n) for n in batch])
        self.assertEqual(self.calls, [[bad]])
        self.assertEqual([current_verdict(r) for r in read(path)], ["both"] * len(rows))
        self.marker.unlink()
        self.args.retry_only = self.args.retry_mismatches = False
        self.calls.clear()
        summary = self.execute(lambda batch: [result(n) for n in batch])
        self.assertEqual([n for batch in self.calls for n in batch],
                         [n for n in names if n not in {r["case"] for r in rows}])
        self.assertEqual(summary["status"], {"pass": 8})
        self.assertEqual([r["case"] for r in read(path)], names)

    def test_storage_limit_bisects_without_counting_the_failed_attempt(self):
        names = [case(i) for i in range(7)]
        path = self.checkpoint(names)

        def outcomes(batch):
            if len(batch) > 4:
                raise cross.StorageLimit
            return [result(n) for n in batch]

        summary = self.execute(outcomes)
        self.assertEqual(self.calls, [names, names[:3], names[3:]])
        self.assertEqual(summary["checked"], 7)
        self.assertEqual([r["probe_batch_size"] for r in read(path)], [3] * 3 + [4] * 4)
        archive, = (self.args.out / "bulk-failures" / "binding_model").glob("*.json.gz")
        original = json.loads(gzip.decompress(archive.read_bytes()))
        self.assertTrue(original["storage_limit"])
        self.assertEqual(original["indices"], list(range(7)))

    def test_interrupted_bulk_run_resumes_only_gaps_in_a_sparse_checkpoint(self):
        names = [case(i) for i in range(6)]
        inline = RANDOM + "iublimithigh.nouab.frag.noia.1"
        path = self.checkpoint(names[:2] + [inline] + names[2:])

        def interrupt(batch):
            self.marker.write_text("{}")
            return [result(n) for n in batch]

        self.assertEqual(self.execute(interrupt)["checked"], 6)
        self.assertEqual([r["index"] for r in read(path)], [0, 1, 3, 4, 5, 6])
        self.marker.unlink()
        summary = self.execute(lambda batch: [result(n, inline=True) for n in batch])
        self.assertEqual(self.calls, [names, [inline]])
        self.assertEqual(summary["status"], {"pass": 6, "mtk_only": 1})
        self.assertEqual([r["index"] for r in read(path)], list(range(7)))
