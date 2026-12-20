"""Both cross directions must also reproduce the mapped feedback buffers."""

import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from gles_coverage import check_feedback, feedback_layout


def mapping(offset, data):
    return struct.pack("<QQ", offset, len(data)) + data


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.samples = mapping(16, b"ABCD") + mapping(0, b"EFGH")
        for stage in ("observed", "mtk_play", "mtk_record", "pvr_play"):
            (self.root / (stage + ".tf")).write_bytes(self.samples)

    def compare(self, forward="Match"):
        row = dict(pvr_to_mtk=forward, mtk_to_pvr="Match")
        check_feedback(self.root, row)
        return row

    def test_all_four_traces_match(self):
        row = self.compare()
        self.assertEqual((row["pvr_to_mtk"], row["mtk_to_pvr"]), ("Match", "Match"))
        self.assertEqual((row["tf_maps"], row["tf_bytes"]), (2, 8))
        hashes = [v for k, v in row.items() if k.endswith("_tf_sha256")]
        self.assertEqual(len(hashes), 4)
        self.assertEqual(len(set(hashes)), 1)

    def test_identical_images_cannot_hide_buffer_or_layout_errors(self):
        for stage, direction in (("mtk_play", "pvr_to_mtk"),
                                 ("mtk_record", "mtk_to_pvr"),
                                 ("pvr_play", "mtk_to_pvr")):
            file = self.root / (stage + ".tf")
            for changed in (self.samples[:-1] + b"I",
                            mapping(0, b"ABCD") + mapping(0, b"EFGH"),
                            mapping(16, b"ABCDEFGH")):
                with self.subTest(stage=stage, changed=changed):
                    file.write_bytes(changed)
                    self.assertEqual(self.compare()[direction], "FeedbackMismatch")
            file.unlink()
            self.assertEqual(self.compare()[direction], "MissingFeedbackReadback")
            file.write_bytes(self.samples)

    def test_invalid_or_missing_reference_never_matches(self):
        for invalid in (b"", mapping(0, b""), self.samples[:-1], self.samples + b"x"):
            self.assertIsNone(feedback_layout(invalid))
            (self.root / "observed.tf").write_bytes(invalid)
            row = self.compare()
            for direction in ("pvr_to_mtk", "mtk_to_pvr"):
                self.assertEqual(row[direction], "MissingFeedbackReadback")
        self.assertEqual(self.compare("ReplayError")["pvr_to_mtk"], "ReplayError")
