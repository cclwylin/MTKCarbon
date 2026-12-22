"""Concurrent probes share a budget. Only the parent owns the ordered dEQP journal."""
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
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
    """Complete each expected window in reverse submission order."""
    def __init__(self, width=2):
        self.width = width
        self.pending = []
        self.submitted = []

    def submit(self, fn, args, selection, amber, allowance):
        future = Future()
        self.submitted.append((selection, allowance))
        self.pending.append((future, fn, (args, selection, amber, allowance)))
        if len(self.pending) == self.width:
            while self.pending:
                item, func, params = self.pending.pop()
                item.set_result(func(*params))
        return future


class CrossParallel(unittest.TestCase):
    def window(self, names=NAMES, retry=(), jobs=2, reserved=30, free=2048, size=2):
        return cross.plan_window(names, retry, size, 1, jobs, reserved * cross.MIB, free * cross.MIB)

    def test_isolate_full_descriptor_copy_results_only_for_compute(self):
        for suffix in ("combined_image_sampler_0", "storage_buffer_4", "mix_array1"):
            self.assertTrue(cross.isolated(COPY + "compute." + suffix))
            self.assertFalse(cross.isolated(COPY + "graphics." + suffix))
        self.assertFalse(cross.isolated(COPY + "compute_other.storage_buffer_4"))
        items = [NAMES[0], (1, COPY + "compute.storage_buffer_5"), NAMES[2]]
        self.assertEqual(self.window(items), [items[:1], items[1:2]])

    def test_boundaries_survive_parallel_selection(self):
        self.assertEqual(self.window(), [NAMES[:2], NAMES[2:4]])
        self.assertEqual(self.window(jobs=1), [NAMES[:2]])
        self.assertEqual(self.window(retry={0, 1}), [NAMES[:1]])
        self.assertEqual(self.window(NAMES[-1:]), [NAMES[-1:]])
        special = (1, "dEQP-VK.compute.shader_object_binary.x")
        items = [NAMES[0], special, NAMES[2]]
        self.assertEqual(self.window(items), [items[:1], [special]])

    def test_four_workers_respect_serial_boundaries_and_short_tail(self):
        self.assertEqual(self.window(jobs=4), [NAMES[:2], NAMES[2:4], NAMES[4:]])
        self.assertEqual(self.window(jobs=4, size=1), [[x] for x in NAMES[:4]])
        self.assertEqual(self.window(jobs=4, retry={0, 1}), [NAMES[:1]])
        isolated = [(i, COPY + f"compute.storage_buffer_{i}") for i in range(5)]
        self.assertEqual(self.window(isolated, jobs=4), [[x] for x in isolated])
        self.assertEqual(self.window(isolated + NAMES, jobs=4), [[x] for x in isolated])

    def test_refill_during_slow_first_probe_preserves_order_and_limits_lookahead(self):
        items = [(i, COPY + f"compute.storage_buffer_{i}") for i in range(12)]
        window = self.window(items, jobs=4)
        release = Event()
        started = []
        args = SimpleNamespace(jobs=4, out=Path("."))

        def fake(args, names, amber, allowance):
            started.append(names[0])
            if names == [items[0][1]]:
                self.assertTrue(release.wait(5), "waiting for the slowest probe blocked refill")
            if names == [items[7][1]]:
                release.set()
            return names

        with ThreadPoolExecutor(max_workers=4) as pool, patch.object(cross, 'probe', fake), \
                patch.object(cross, 'paused', return_value=False), \
                patch.object(cross.shutil, 'disk_usage', return_value=SimpleNamespace(free=2 << 30)):
            results = cross.execute_window(args, pool, window, False, 30 * cross.MIB)
            first = next(results)
            self.assertTrue(release.is_set())
            self.assertLessEqual(len(started), 8)
            self.assertEqual([r[1] for r in [first, *results]], [[n] for _, n in items])
        self.assertCountEqual(started, [n for _, n in items])

    def test_drop_in_free_space_drains_already_started_probes_only(self):
        items = [(i, COPY + f"compute.storage_buffer_{i}") for i in range(10)]
        args = SimpleNamespace(jobs=4, out=Path("."))
        with patch.object(cross, 'probe', return_value=[]), patch.object(cross, 'paused', return_value=False), \
                patch.object(cross.shutil, 'disk_usage', return_value=SimpleNamespace(free=900 * cross.MIB)):
            results = list(cross.execute_window(args, ReversedPool(4), self.window(items, jobs=4), False, 0))
        self.assertEqual([r[0] for r in results], [[x] for x in items[:4]])

    def test_room_for_parallel_probes_required(self):
        for jobs in (2, 3, 4):
            for kw in (dict(free=1151), dict(reserved=193)):
                self.assertEqual(self.window(jobs=jobs, **kw), [NAMES[:2]])
        large = (3, "dEQP-VK.api.copy_and_blit.core.use_after_copy.data.1024x1024x1")
        for items in ([large, NAMES[0]], [NAMES[0], large], [*NAMES[:2], large]):
            self.assertEqual(len(self.window(items)), 1)
        for pos in (2, 3):
            items = [*NAMES[:pos], large, NAMES[-1]]
            self.assertEqual(self.window(items, jobs=4, size=1), [[x] for x in NAMES[:pos]])

    def test_shared_budget_and_serial_recheck_in_middle_of_window(self):
        for width in (3, 4):
            window = self.window(NAMES[:width], jobs=4, size=1)
            pool = ReversedPool(width)
            calls = []

            def fake(args, names, amber, allowance):
                calls.append((names[0], allowance))
                if names[0] == NAMES[1][1] and allowance < 192 * cross.MIB:
                    raise cross.StorageLimit
                return [names[0]]

            with patch.object(cross, 'probe', fake), patch.object(cross, 'paused', return_value=False):
                result = list(cross.execute_window(SimpleNamespace(jobs=4), pool, window, False, 30 * cross.MIB))
            self.assertEqual([r[1] for r in result], [[n] for _, n in NAMES[:width]])
            self.assertEqual([a for _, a in pool.submitted], [354 * cross.MIB // width] * width)
            self.assertEqual(calls[-1], (NAMES[1][1], 192 * cross.MIB))
            self.assertEqual(len(calls), width + 1)

    def test_capped_probe_rechecked_without_skipping_a_range(self):
        pool = ReversedPool()
        calls = []

        def fake(args, names, amber, allowance):
            calls.append((names[0], allowance))
            if names[0] == NAMES[0][1]:
                raise cross.StorageLimit
            return []

        with patch.object(cross, 'probe', fake):
            result = list(cross.execute_window(SimpleNamespace(jobs=2), pool, self.window(), False, 30 * cross.MIB))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][:2], (NAMES[:2], None))
        self.assertEqual([n for _, n in calls], [177 * cross.MIB] * 2 + [192 * cross.MIB])
        self.assertEqual(calls[-1][0], NAMES[0][1])

    def test_pause_resume_and_reverse_completion_publish_each_index_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(native=root / "native", out=root / "out", batch=1, jobs=4, retry_batch=1,
                                   retry_errors=False, retry_only=False, retry_mismatches=False, follow=False)
            path = Path("batches/compute/00000000.json.gz")
            (args.native / path).parent.mkdir(parents=True)
            args.out.mkdir()
            atomic(args.native / path, dict(rows=[[i, name, "Pass", ""] for i, name in NAMES]))
            family = dict(native=dict(Pass=len(NAMES)))
            atomic(args.native / "progress.json", dict(all=family, families=dict(compute=family)))
            manifest = dict(families=["compute"], counts=dict(compute=len(NAMES)))
            marker = root / "repair-request.json"
            pool = ReversedPool(4)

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
                self.assertEqual(len(pool.submitted), 4)
                self.assertEqual(json.loads((args.out / 'progress.json').read_text())['checked'], 2)
                # Simulate a verified repair before a restart from the stored prefix.
                rows = saved()
                rows[1]["status"] = "no_readback"
                atomic(args.out / path, dict(rows=rows))
                marker.unlink()
                pool.width = 3
                cross.run(args, manifest, pool)
                self.assertEqual([r["index"] for r in saved()], list(range(5)))
                self.assertEqual(json.loads((args.out / 'progress.json').read_text())['status'], {"no_readback": 5})
                self.assertFalse(marker.exists())
                cross.run(args, manifest, pool)
                self.assertEqual(len(pool.submitted), 7)
