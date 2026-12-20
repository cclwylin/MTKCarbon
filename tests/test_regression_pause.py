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
        run = Mock(return_value=result)
        with patch("builtins.print"):
            retry_batch(self.path, self.history, run, lambda: False)
        run.assert_called_once_with("changed")
        self.assertEqual((self.history / self.path.name).read_bytes(), self.original)
        return json.loads(gzip.decompress(self.path.read_bytes()))

    def test_retry_preserves_others_and_archives_original(self):
        repaired = dict(self.bad, cross="Both")
        self.assertEqual(self.recheck(repaired), [*self.rows[:2], repaired])

    def test_changed_reference_cannot_pass(self):
        repaired = dict(self.bad, cross="Both", reference_sha256="b" * 64)
        self.assertEqual(self.recheck(repaired), self.rows)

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
