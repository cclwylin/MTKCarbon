"""Exercise the public playback command with small mocked backend outputs."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

import writer


class LastOnlyCLI(unittest.TestCase):
    def setUp(self):
        self.main = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'MTKCarbon'))['main']
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / 'scene.pvrcbn'
        self.out = Path(tmp.name) / 'frame.raw'

    def run_play(self, *opts):
        argv = ['MTKCarbon', 'play', str(self.src), '--frames', '60', '-o', str(self.out), *opts]
        stream = StringIO()
        with patch('sys.argv', argv), redirect_stdout(stream):
            self.main()
        return json.loads(stream.getvalue())

    def test_auto_detect_window_snapshot(self):
        self.src.write_bytes(writer.metadata() + writer.pack('4I', 12, 5, 1, 0x30006))
        with patch('full.play_with_extent', return_value=(b'abcd', 1, 1)) as play:
            result = self.run_play('--last-only')
            play.assert_called_once_with(self.src, 60, last_only=True, report=result)
        self.assertEqual(result['frames'], 60)
        self.assertEqual(result['readback_frame'], 59)
        self.assertEqual(result['readback_frames'], 1)
        self.assertEqual(result['readback'][0]['bytes'], 4)
        self.assertEqual(self.out.read_bytes(), b'abcd')

    def test_default_report_unchanged(self):
        with patch('gles_play.play_with_format', return_value=(b'abcd'*60, 'RGBA8')) as play:
            result = self.run_play('--profile', 'gles')
            play.assert_called_once_with(self.src, frames=60, last_only=False)
        self.assertNotIn('readback_frame', result)
        self.assertEqual(result['readback'][0]['bytes'], 240)

    def test_offscreen_blocks_mixed_sampling(self):
        for opt in ('--skip-waits', '--wait-stride'):
            with self.subTest(opt=opt), patch('benchmark_stream.play_buffer') as run:
                with self.assertRaisesRegex(ValueError, 'wait sampling'):
                    self.run_play('--profile', 'offscreen', '--last-only', opt, '2')
                run.assert_not_called()
                self.assertFalse(self.out.exists())
