"""Exercise window snapshot playback with two frames and one real present."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import full_stream
import snapshot_trim
from snapshot_vk import registry_path
from test_snapshot_vk import _START, _SURFACE
from writer import call, pack


def two_frames():
    # Input UIDs 5–9 set up the device, surface, queue, swapchain and image list.
    queue = call(0x10011, 'QIIQQ', 15, 0, 0, 1, 17)
    swap = (call(0x20010099, 'QQIQIQ', 15, 1, 1000001000, 0, 0, 16)
            + pack('9IQ4IQ', 3, 37, 0, 16, 8, 1, 0x13, 0, 0, 0, 1, 1, 2, 1, 0)
            + pack('QQiQI', 0, 1, 0, 18, 3))
    images = call(0x1009B, 'QQQQiI4Q', 15, 18, 1, 1, 0, 3, 3, 20, 21, 22)
    acquire = call(0x2000009C, '6QiI', 15, 18, 100, 23, 0, 1, 0, 0)
    draw = call(0x6A, 'QIIII', 19, 7, 1, 0, 0)
    submit = (call(18, 'QIQQIQI', 17, 1, 1, 1, 4, 0, 1)
              + pack('5QII3QI3QQi', 1, 1, 23, 1, 1, 1024, 1, 1, 1, 19, 1, 1, 1, 24, 25, 0))
    idle = call(19, 'Qi', 17, 0)
    present = call(157, 'QQIQI3QI5QIQi', 17, 1, 1000001001, 0, 1, 1, 1, 24,
                   1, 1, 1, 18, 1, 1, 0, 0, 0)
    source = (_START + _SURFACE + queue + swap + images
              + (acquire + draw + submit + idle + present) * 2)
    return full_stream.WindowSnapshot(source, {}), (acquire, draw, submit, idle, present)


@unittest.skipUnless(registry_path().is_file(), "Vulkan registry vk.xml unavailable")
class SnapshotLastOnly(unittest.TestCase):
    def test_trim_scans_past_native_limit_without_replaying_the_tail(self):
        snapshot, _ = two_frames()
        # Five header records, five setup records, then five per frame.
        with patch.object(snapshot_trim, '_MAX_REPLAY_RECORDS', 15):
            first = snapshot_trim.Stream(snapshot.calls)
            first.decode(snapshot.records, 0)
            self.assertEqual((first.total, len(first.reference)), (2, 10))
            with self.assertRaisesRegex(ValueError, 'replay record limit'):
                snapshot_trim.Stream(snapshot.calls).decode(snapshot.records, 1)
            with TemporaryDirectory() as folder, self.assertRaisesRegex(ValueError, 'replay record limit'):
                snapshot_trim._write_reference(first, Path(folder), [call(19, 'Qi', 17, 0)])
            with patch.object(snapshot_trim, '_MAX_SOURCE_RECORDS', 19), \
                    self.assertRaisesRegex(ValueError, 'source record limit'):
                snapshot_trim.Stream(snapshot.calls).decode(snapshot.records, 0)
            with self.assertRaisesRegex(ValueError, 'external data at UID 19'):
                snapshot_trim.Stream(snapshot.calls).decode({19: b'extra'}, 0)

    def test_preserve_work_and_waits_without_checkpoint(self):
        snapshot, (acquire, draw, submit, idle, present) = two_frames()
        with TemporaryDirectory() as folder, patch.object(snapshot_trim.History, 'packets') as checkpoint:
            calls, data = snapshot_trim.prepare_last_only(snapshot, Path(folder), 2)
            checkpoint.assert_not_called()
            self.assertEqual(data.read_bytes(), b'')
            replay = calls.read_bytes()
            middle = snapshot_trim._sync(17, wait=24) + snapshot_trim._sync(17, signal=23)
            work = draw + submit + idle
            self.assertIn(acquire + work + middle + work + present, replay)
            self.assertEqual(replay.count(present), 1)
            self.assertEqual(replay.count(acquire), 1)

    def test_wrong_frame_count_writes_nothing(self):
        snapshot, _ = two_frames()
        with TemporaryDirectory() as folder:
            for count in (0, 1, 3, 1001):
                with self.subTest(count=count), self.assertRaises(ValueError):
                    snapshot_trim.prepare_last_only(snapshot, Path(folder), count)
                self.assertEqual(list(Path(folder).iterdir()), [])
