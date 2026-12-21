"""A rejected flush must never authorize a partial upload or differing call."""
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_flush_probe import ARRAY, BUFFER_OPS, FlushProbe
from gles_play import Stream


class FlushProbeTests(unittest.TestCase):
    def setUp(self):
        p = self.player = FlushProbe.__new__(FlushProbe)
        p.index = 2
        p.log_reads = 0
        p.operations = list(BUFFER_OPS[:6])
        p.current = 1
        p.s = Stream.__new__(Stream)
        self.driver = {name: Mock(return_value=1) for name in (
            "glMapBufferRange", "glFlushMappedBufferRange", "glUnmapBuffer", "glGetError",
        )}
        self.driver["glGetError"].return_value = 0x501
        p.ctx = SimpleNamespace(context=1, check=Mock(), fn=lambda name, *_: self.driver[name],
                                bindings={ARRAY: 1}, buffer_sizes={1: 32}, mapped=(ARRAY, 0, 16, 0x12))

    def write(self, key=1, offset=0, size=-1, tag=0x020000AB, error=0x501, query=0x501):
        self.player.s.pos = 0
        self.player.s.data = struct.pack("<IqqIIqqQIIQI", key, offset, size, tag, ARRAY, 0, -1,
                                         1, error, 0x0200003C, 0, query)
        self.player.gl(0x20001)

    def test_negative_marker_replays_original_command(self):
        self.write()
        self.driver["glFlushMappedBufferRange"].assert_called_once_with(ARRAY, 0, -1)
        self.assertEqual(self.player.s.get("IQI"), (0x0200003C, 0, 0x501))

    def test_reject_other_metadata_or_error(self):
        for args in (dict(key=2), dict(offset=1), dict(size=-2), dict(tag=0x0200000D),
                     dict(error=0), dict(query=0x502)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.write(**args)
        self.driver["glFlushMappedBufferRange"].assert_not_called()

    def test_incomplete_probe_outputs_and_missing_logs_fail(self):
        self.player.run = Mock(return_value=[])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.player.verify()
        self.player.operations = list(BUFFER_OPS)
        self.player.index = 9
        with self.assertRaisesRegex(ValueError, "debug log count"):
            self.player.verify(log=True)
        self.player.run.return_value = [b"image"]
        with self.assertRaisesRegex(ValueError, "unexpected flush readback"):
            self.player.verify()
