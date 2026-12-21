"""Make sure a repair cannot hide a failed case or change its reference."""

import gzip
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from gles_all_cross import retry_batch
from regression_pause import gles_issue, paused, request_pause


class RepairTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name, "00000001.json.gz")
        self.history = Path(work.name, "retries")
        self.no_reference = dict(
            name="query", cross="NoReference", reference="NoReadback",
            pvr_to_mtk_result="MissingReplayReadback",
            mtk_to_pvr_result="MissingCaptureReadback",
        )
        self.good = dict(name="pass", cross="Both", reference="Comparable",
                         reference_sha256="a" * 64, images=1, rectangles=[[0, 0, 1, 1]])
        self.bad = dict(self.good, name="changed", cross="OneDirection")
        self.rows = [self.no_reference, self.good, self.bad]
        self.original = gzip.compress(json.dumps(self.rows).encode())
        self.path.write_bytes(self.original)

    def test_marker_keeps_the_first_issue(self):
        marker = self.path.parent / "stop.json"
        with patch.dict(os.environ, MTK_DEQP_PAUSE=str(marker)):
            self.assertFalse(paused())
            request_pause("texture", "Mismatch")
            request_pause("buffer", "Mismatch")
            self.assertTrue(paused())
            self.assertEqual(json.loads(marker.read_bytes())["case"], "texture")

    def test_only_missing_readbacks_can_be_noncomparable(self):
        self.assertFalse(gles_issue(self.no_reference))
        self.assertTrue(gles_issue(dict(self.no_reference, reference="ObservationFailed")))
        self.assertTrue(gles_issue(dict(self.no_reference, pvr_to_mtk_result="DecodeError")))
        self.assertTrue(gles_issue(dict(self.no_reference, mtk_to_pvr_result="UnsupportedCapture")))

    def recheck(self, result):
        self.path.write_bytes(self.original)
        run = Mock(return_value=result)
        with patch("builtins.print"):
            retry_batch(self.path, self.history, run, lambda: False)
        run.assert_called_once_with(self.bad["name"])
        self.assertEqual((self.history / self.path.name).read_bytes(), self.original)
        return json.loads(gzip.decompress(self.path.read_bytes()))

    def test_retry_preserves_others_and_archives_original(self):
        repaired = dict(self.bad, cross="Both")
        self.assertEqual(self.recheck(repaired), [*self.rows[:2], repaired])

    def test_changed_reference_cannot_pass(self):
        repaired = dict(self.bad, cross="Both", reference_sha256="b" * 64)
        self.assertEqual(self.recheck(repaired), self.rows)

    def map_retry(self, extent="full", **changes):
        name = "dEQP-GLES3.functional.buffer.map.read.map_write.array_" + extent
        ref = "a" * 64
        self.bad.clear()
        self.bad.update(name=name, cross="NotVerified", reference="UnverifiedReadback", images=0,
                        reference_sha256=ref, mtk_play_sha256=ref, observed="Pass")
        self.bad.update(changes)
        self.original = gzip.compress(json.dumps(self.rows).encode())
        self.path.write_bytes(self.original)
        start, size = (0, 1019) if extent == "full" else (17, 501)
        maps = [["8892", "0", "1019", "2"], ["8892", str(start), str(size), "1"]]
        return dict(self.bad, cross="Both", reference="Comparable", mtk_play_sha256=ref,
                    typed_sha256=ref, mtk_live_sha256=ref, pvr_play_sha256=ref,
                    typed_observer="Pass", mtk_record="Pass", pvr_record="Pass", live="Match",
                    pvr_to_mtk="Match", mtk_to_pvr="Match", mtk_to_pvr_result="Match", pvr_to_mtk_result="Match",
                    reads=[["8892", size]], pvr_play_reads=[["8892", size]], native_maps=maps, pvr_play_maps=maps)

    def test_map_retry_proves_missing_layout_for_original_bytes(self):
        for extent in ("full", "partial"):
            repaired = self.map_retry(extent)
            self.assertEqual(self.recheck(repaired), [*self.rows[:2], repaired])

    def test_write_retry_requires_complete_read_and_original_write_range(self):
        for extent, start, size in (("full", "0", "1019"), ("partial", "17", "501")):
            name = "dEQP-GLES3.functional.buffer.map.write.map_read.array_" + extent
            repaired = self.map_retry(name=name)
            maps = [["8892", start, size, "2"], ["8892", "0", "1019", "1"]]
            repaired.update(native_maps=maps, pvr_play_maps=maps)
            self.assertEqual(self.recheck(repaired), [*self.rows[:2], repaired])
            wrong = [maps[0], ["8892", "17", "501", "1"]]
            self.assertEqual(self.recheck(dict(repaired, native_maps=wrong, pvr_play_maps=wrong)), self.rows)
            self.assertEqual(self.recheck(dict(repaired, pvr_play_sha256="b" * 64)), self.rows)

    def test_rejected_read_write_map_retry_requires_original_hash_and_both_full_reads(self):
        name = "dEQP-GLES3.functional.buffer.map.read_write.map_read.array_partial"
        repaired = self.map_retry(name=name)
        del self.bad["mtk_play_sha256"]
        self.bad.update(pvr_record="Pass", pvr_to_mtk_result="RejectedReplayCall",
                        mtk_play_reason="MTKCarbon: GLES offset 0xc0dc, opcode 0x20000cf: unsupported storage map")
        self.original = gzip.compress(json.dumps(self.rows).encode())
        reads = [["8892", 1019]] * 2
        maps = [["8892", "0", "1019", "1"], ["8892", "17", "501", "3"], ["8892", "0", "1019", "1"]]
        repaired.update(native_maps=maps, pvr_play_maps=maps, reads=reads, pvr_play_reads=reads)
        self.assertEqual(self.recheck(repaired), [*self.rows[:2], repaired])
        for change in (dict(mtk_play_sha256="b" * 64), dict(reads=reads[:1], pvr_play_reads=reads[:1]),
                       dict(native_maps=maps[1:], pvr_play_maps=maps[1:]), dict(reference_sha256="c" * 64)):
            self.assertEqual(self.recheck(dict(repaired, **change)), self.rows)
        for old in (dict(mtk_play_sha256="d" * 64), dict(mtk_play_reason="unknown failure")):
            self.original = gzip.compress(json.dumps([*self.rows[:2], dict(self.bad, **old)]).encode())
            self.assertEqual(self.recheck(repaired)[-1], dict(self.bad, **old))

    def test_texture_store_retry_only_recovers_the_missing_read_map(self):
        name = "dEQP-GLES31.functional.image_load_store.buffer.store.rgba32f"
        repaired = self.map_retry(name=name, mtk_live_sha256="a" * 64, mtk_record="Pass",
                                  pvr_record="Pass", pvr_to_mtk_result="RejectedReplayCall",
                                  mtk_play_reason="MTKCarbon: GLES offset 0xdb50, opcode 0x20000cf: "
                                                  "invalid texture buffer mapping")
        del self.bad["mtk_play_sha256"]
        self.original = gzip.compress(json.dumps(self.rows).encode())
        maps = [["8c2a", "0", "1024", "1"]]
        reads = [["8c2a", 1024]]
        repaired.update(native_maps=maps, pvr_play_maps=maps, reads=reads, pvr_play_reads=reads)
        self.assertEqual(self.recheck(repaired), [*self.rows[:2], repaired])
        for change in (dict(mtk_play_sha256="b" * 64), dict(pvr_play_maps=[]),
                       dict(reads=[["8c2a", 512]], pvr_play_reads=[["8c2a", 512]]),
                       dict(native_maps=[["8c2a", "1", "1024", "1"]])):
            self.assertEqual(self.recheck(dict(repaired, **change)), self.rows)
        for change in (dict(mtk_live_sha256="b" * 64), dict(mtk_play_reason="unrelated"),
                       dict(pvr_play_sha256="b" * 64), dict(reads=[["90d2", 1024]])):
            original = [*self.rows[:2], dict(self.bad, **change)]
            self.original = gzip.compress(json.dumps(original).encode())
            self.assertEqual(self.recheck(repaired), original)

    def test_map_retry_rejects_mismatches_even_when_both_claimed(self):
        repaired = self.map_retry()
        maps = repaired["native_maps"]
        for field in ("reference_sha256", "typed_sha256", "mtk_live_sha256", "pvr_play_sha256",
                      "mtk_play_sha256", "pvr_to_mtk_result", "mtk_to_pvr_result", "typed_observer",
                      "pvr_play_reads", "pvr_play_maps", "native_maps", "reads"):
            with self.subTest(field=field):
                self.assertEqual(self.recheck(dict(repaired, **{field: "b" * 64})), self.rows)
        for changed in (maps[1:], maps[::-1], [maps[0], ["8892", "17", "501", "1"]]):
            self.assertEqual(self.recheck(dict(repaired, native_maps=changed, pvr_play_maps=changed)), self.rows)
        wrong = [["8892", 500]]
        self.assertEqual(self.recheck(dict(repaired, reads=wrong, pvr_play_reads=wrong)), self.rows)

    def test_map_retry_never_replaces_old_evidence_or_guesses_an_unknown_layout(self):
        for old in (dict(mtk_play_sha256="b" * 64), dict(native_maps=[["8892", "0", "3", "1"]]),
                    dict(reads=[["8892", 999]]), dict(reference="Comparable"), dict(extent="unknown")):
            with self.subTest(old=old):
                self.assertEqual(self.recheck(self.map_retry(**old)), self.rows)

    def test_wrong_region_cannot_pass(self):
        repaired = dict(self.bad, cross="Both", rectangles=[[1, 0, 1, 1]])
        self.assertEqual(self.recheck(repaired), self.rows)

    def test_same_image_with_changed_transform_feedback_cannot_pass(self):
        self.bad["observed_tf_sha256"] = "a" * 64
        self.original = gzip.compress(json.dumps(self.rows).encode())
        self.path.write_bytes(self.original)
        repaired = dict(self.bad, cross="Both", observed_tf_sha256="b" * 64)
        self.assertEqual(self.recheck(repaired), self.rows)

    def test_same_region_from_changed_attachment_cannot_pass(self):
        self.bad["reference_surfaces"] = [[1, 512, 512, 0x1908]]
        self.original = gzip.compress(json.dumps(self.rows).encode())
        self.path.write_bytes(self.original)
        repaired = dict(self.bad, cross="Both", reference_surfaces=[[1, 256, 512, 0x1908]])
        self.assertEqual(self.recheck(repaired), self.rows)

    def test_same_typed_bytes_from_different_region_cannot_pass(self):
        self.bad.pop("rectangles")
        self.bad.update(images=0, reads=[["1404", 230400]], typed_rectangles=[[0, 0, 160, 90]])
        self.original = gzip.compress(json.dumps(self.rows).encode())
        self.path.write_bytes(self.original)
        repaired = dict(self.bad, cross="Both", typed_rectangles=[(0, 0, 90, 160)])
        self.assertEqual(self.recheck(repaired), self.rows)

    def test_live_tuple_and_json_rectangle_have_same_extent(self):
        repaired = dict(self.bad, cross="Both", rectangles=[(0, 0, 1, 1)])
        self.assertEqual(self.recheck(repaired)[-1], dict(self.bad, cross="Both"))

    def test_reference_cannot_disappear_on_retry(self):
        self.assertEqual(self.recheck(dict(self.no_reference, name="changed")), self.rows)
