"""Query validation in the three GLES31 debug negative-coverage modes."""
import ctypes as C
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream
from gles_record import encode, query_probe_packet
from writer import pack


def event(op, a, b, error):
    return pack("6I", 0x115, op, a, b, 0x10A, error)


class QueryProbeTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1, check=Mock(), queries={1: 101, 2: 102, 3: 103}, query_targets={},
            fn=lambda name, *types: getattr(self.driver, name))

    def replay(self, op, a, b, error, *, actual=None, recorded=None):
        data, offset = query_probe_packet(event(op, a, b, error), 0)
        self.assertEqual(offset, 24)
        if recorded is not None:
            data = data[:-4] + pack("I", recorded)
        with patch("gles_play._read", return_value=([data], {})):
            s = self.player.s = Stream("memory")
        self.driver.glGetError.return_value = error if actual is None else actual
        self.assertEqual(s.get(), 0x02000000 | op)
        self.player.gl(op)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, error))
        self.assertEqual(s.pos, len(data))

    def test_negative_count_keeps_signed_count_and_checks_driver(self):
        self.replay(0xAD, 0xFFFFFFFF, 1, 0x501)
        count, pointer = self.driver.glGenQueries.call_args.args
        self.assertEqual(count, -1)
        self.assertTrue(pointer)
        self.replay(0x9F, 0xFFFFFFFF, 0, 0x501)
        self.driver.glDeleteQueries.assert_called_once_with(-1, None)
        self.assertEqual(self.ctx.queries, {1: 101, 2: 102, 3: 103})
        with self.assertRaisesRegex(ValueError, "glDeleteQueries error mismatch"):
            self.replay(0x9F, 0xFFFFFFFF, 0, 0x501, actual=0)

    def test_live_slot_and_target_mismatch(self):
        active = {0x8C2F: 101, 0x8C88: 102}

        def current(target, pname, pointer):
            self.assertEqual(pname, 0x8865)
            C.cast(pointer, C.POINTER(C.c_int))[0] = active[target]

        self.driver.glGetQueryiv.side_effect = current
        self.replay(0x8E, 0xFFFFFFFF, 1, 0x500)
        self.assertFalse(self.ctx.query_targets)
        self.replay(0x8E, 0x8C2F, 1, 0)
        self.replay(0x8E, 0x8C2F, 2, 0x502)
        self.replay(0x8E, 0x8D6A, 2, 0x502)
        self.driver.glBeginQuery.assert_called_with(0x8D6A, 102)
        self.replay(0x8E, 0x8C88, 2, 0)
        self.replay(0x8E, 0x8C88, 3, 0x502)
        self.replay(0x8E, 0x8C88, 1, 0x502)
        self.driver.glBeginQuery.assert_called_with(0x8C88, 101)
        self.assertEqual(self.ctx.query_targets, {1: 0x8C2F, 2: 0x8C88})
        self.replay(0x8E, 0x8C2F, 0, 0x502)
        self.driver.glBeginQuery.assert_called_with(0x8C2F, 0)
        active[0x8C88] = 0
        with self.assertRaisesRegex(ValueError, "unexpected recorded glBeginQuery error"):
            self.replay(0x8E, 0x8C88, 3, 0x502)

    def test_end_checks_recorded_and_actual_errors(self):
        with self.assertRaisesRegex(ValueError, "inconsistent glEndQuery probe error"):
            self.replay(0xA8, 0x8C88, 0, 0x502, recorded=0)
        self.driver.glEndQuery.assert_not_called()
        self.replay(0xA8, 0xFFFFFFFF, 0, 0x500)
        self.replay(0xA8, 0x8C88, 0, 0x502)
        with self.assertRaisesRegex(ValueError, "glEndQuery error mismatch"):
            self.replay(0xA8, 0x8C2F, 0, 0x502, actual=0)

    def test_grouped_ends_require_one_observed_success(self):
        log = pack("4I", 0x115, 0xA8, 0x8C2F, 0) + event(0xA8, 0x8C88, 0, 0)
        first, offset = query_probe_packet(log, 0)
        second, offset = query_probe_packet(log, offset)
        self.assertEqual(offset, len(log))
        self.assertEqual(first, pack("IIQ", 0x020000A8, 0x8C2F, 0))
        self.assertEqual(second, pack("IIQIQI", 0x020000A8, 0x8C88, 0, 0x0200003C, 0, 0))
        with self.assertRaises(ValueError):
            query_probe_packet(log[:-4] + pack("I", 0x502), 0)

    def test_probe_is_opt_in_and_rejects_unobserved_calls(self):
        valid = event(0xAD, 0xFFFFFFFF, 1, 0x501)
        with self.assertRaisesRegex(ValueError, "unexpected GLES query probe"):
            encode(valid, 1)
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(valid, 1, fragment_probe=True)
        for bad in (valid[:-8], event(0xAD, 0xFFFFFFFF, 0, 0x501), event(0x9F, 0xFFFFFFFF, 1, 0x501),
                    event(0xA8, 0xFFFFFFFF, 0, 0x502), event(0x8E, 0x8C2F, 0, 0)):
            with self.subTest(event=bad), self.assertRaisesRegex(ValueError, "GLES query probe"):
                encode(bad, 1, fragment_probe=True)
