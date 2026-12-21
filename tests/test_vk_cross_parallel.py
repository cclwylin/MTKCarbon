"""Two probes may run together. Only the parent owns the ordered dEQP journal."""
from concurrent.futures import Future
import gzip
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import vk_all_cross as cross
from vk_all import atomic


COPY = "dEQP-VK.binding_model.descriptor_copy."
NAMES = [(i, f"dEQP-VK.compute.basic.case{i}") for i in range(5)]


class ReversedPool:
    """Complete the second speculative batch before the first one."""
    def __init__(self):
        self.pending = []
        self.submitted = []

    def submit(self, fn, args, selection, amber, allowance):
        future = Future()
        self.submitted.append((selection, allowance))
        self.pending.append((future, fn, (args, selection, amber, allowance)))
        if len(self.pending) == 2:
            while self.pending:
                item, func, params = self.pending.pop()
                item.set_result(func(*params))
        return future


class CrossParallel(unittest.TestCase):
    def window(self, names=NAMES, retry=(), parallel=True, reserved=30, free=2048):
        return cross.plan_window(names, retry, 2, 1, parallel, reserved * cross.MIB, free * cross.MIB)

    def test_isolate_full_descriptor_copy_results_only_for_compute(self):
        for suffix in ("combined_image_sampler_0", "storage_buffer_4", "mix_array1"):
            self.assertTrue(cross.isolated(COPY + "compute." + suffix))
            self.assertFalse(cross.isolated(COPY + "graphics." + suffix))
        self.assertFalse(cross.isolated(COPY + "compute_other.storage_buffer_4"))
        items = [NAMES[0], (1, COPY + "compute.storage_buffer_5"), NAMES[2]]
        self.assertEqual(self.window(items), [items[:1], items[1:2]])

    def test_boundaries_survive_parallel_selection(self):
        self.assertEqual(self.window(), [NAMES[:2], NAMES[2:4]])
        self.assertEqual(self.window(parallel=False), [NAMES[:2]])
        self.assertEqual(self.window(retry={0, 1}), [NAMES[:1]])
        self.assertEqual(self.window(NAMES[-1:]), [NAMES[-1:]])
        special = (1, "dEQP-VK.compute.shader_object_binary.x")
        items = [NAMES[0], special, NAMES[2]]
        self.assertEqual(self.window(items), [items[:1], [special]])

    def test_room_for_both_probes_required(self):
        for kw in (dict(free=1151), dict(reserved=193)):
            self.assertEqual(self.window(**kw), [NAMES[:2]])
        large = (3, "dEQP-VK.api.copy_and_blit.core.use_after_copy.data.1024x1024x1")
        for items in ([large, NAMES[0]], [NAMES[0], large], [*NAMES[:2], large]):
            self.assertEqual(len(self.window(items)), 1)

    def test_capped_probe_rechecked_without_skipping_a_range(self):
        pool = ReversedPool()
        calls = []

        def fake(args, names, amber, allowance):
            calls.append((names[0], allowance))
            if names[0] == NAMES[0][1]:
                raise cross.StorageLimit
            return []

        with patch.object(cross, 'probe', fake):
            result = list(cross.execute_window(None, pool, self.window(), False, 30 * cross.MIB))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][:2], (NAMES[:2], None))
        self.assertEqual([n for _, n in calls], [177 * cross.MIB] * 2 + [192 * cross.MIB])
        self.assertEqual(calls[-1][0], NAMES[0][1])

    def test_pause_resume_and_reverse_completion_publish_each_index_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(native=root / "native", out=root / "out", batch=2, retry_batch=1,
                                   retry_errors=False, retry_only=False, retry_mismatches=False, follow=False)
            path = Path("batches/compute/00000000.json.gz")
            (args.native / path).parent.mkdir(parents=True)
            args.out.mkdir()
            atomic(args.native / path, dict(rows=[[i, name, "Pass", ""] for i, name in NAMES]))
            family = dict(native=dict(Pass=len(NAMES)))
            atomic(args.native / "progress.json", dict(all=family, families=dict(compute=family)))
            manifest = dict(families=["compute"], counts=dict(compute=len(NAMES)))
            marker = root / "repair-request.json"
            pool = ReversedPool()

            def saved():
                return json.loads(gzip.decompress((args.out / path).read_bytes()))["rows"]

            def fake(args, names, amber, allowance):
                return [dict(case=n, status="native_error" if n == NAMES[1][1] else "no_readback")
                        for n in names]

            with patch.dict(os.environ, MTK_DEQP_PAUSE=str(marker)), patch.object(cross, 'probe', fake), \
                    patch.object(cross.shutil, 'disk_usage', return_value=SimpleNamespace(free=2 << 30)):
                cross.run(args, manifest, pool)
                self.assertEqual(json.loads(marker.read_text())["case"], NAMES[1][1])
                self.assertEqual([r["index"] for r in saved()], [0, 1])
                self.assertEqual(len(pool.submitted), 2)
                self.assertEqual(json.loads((args.out / 'progress.json').read_text())['checked'], 2)
                # Simulate a verified repair before a restart from the stored prefix.
                rows = saved()
                rows[1]["status"] = "no_readback"
                atomic(args.out / path, dict(rows=rows))
                marker.unlink()
                args.batch = 1
                cross.run(args, manifest, pool)
                self.assertEqual([r["index"] for r in saved()], list(range(5)))
                self.assertEqual(json.loads((args.out / 'progress.json').read_text())['status'], {"no_readback": 5})
                self.assertFalse(marker.exists())
                cross.run(args, manifest, pool)
                self.assertEqual(len(pool.submitted), 4)
