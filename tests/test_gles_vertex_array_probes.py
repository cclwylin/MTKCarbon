"""Rejected VAO and array index probes must leave playback state intact."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import PTR, encode, pack, vertex_array_probe_packet


class VertexArrayProbeTests(unittest.TestCase):
    @staticmethod
    def event(op, arg, extra=0, limit=0, error=0x501):
        return pack("7I", 0x11A, op, arg, extra, limit, 0x10A, error)

    @staticmethod
    def player(raw, error=0x501, limit=16):
        packet, end = vertex_array_probe_packet(raw, 0)
        assert end == len(raw)
        player = Player.__new__(Player)
        player.s = Stream.__new__(Stream)
        player.s.data = packet
        player.s.pos = 4
        player.current = 1
        driver = Mock()
        driver.glGetError.return_value = error
        player.ctx = SimpleNamespace(context=1, check=Mock(), binding=Mock(return_value=limit),
                                     enabled={0}, divisors={0: 1}, vaos={1: 3},
                                     fn=lambda name, *_: getattr(driver, name))
        return player, driver

    def test_rejected_index_cannot_mutate_tracked_state(self):
        for op, fn in ((39, "glDisableVertexAttribArray"), (43, "glEnableVertexAttribArray"),
                       (0xEF, "glVertexAttribDivisor")):
            raw = self.event(op, 16, limit=16)
            p, driver = self.player(raw)
            p.gl(op)
            getattr(driver, fn).assert_called_once_with(*((16, 0) if op == 0xEF else (16,)))
            self.assertEqual(p.ctx.enabled, {0})
            self.assertEqual(p.ctx.divisors, {0: 1})
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x501))
            p, driver = self.player(raw, limit=17)
            with self.assertRaises(ValueError):
                p.gl(op)
            self.assertFalse(driver.mock_calls)
            p, _ = self.player(raw, error=0)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                p.gl(op)

    def test_unused_array_addresses_are_local(self):
        for op, fn in ((0x329, "glGenVertexArrays"), (0x328, "glDeleteVertexArrays")):
            raw = self.event(op, 0xFFFFFFFF, int(op == 0x329))
            p, driver = self.player(raw)
            p.gl(op)
            count, array = getattr(driver, fn).call_args.args
            self.assertEqual(count, -1)
            self.assertEqual(array is None, op == 0x328)
            self.assertNotEqual(array, PTR)
            self.assertEqual(p.ctx.vaos, {1: 3})
            p, driver = self.player(raw)
            p.s.data = p.s.data[:-4] + pack("I", 0)
            with self.assertRaises(ValueError):
                p.gl(op)
            self.assertFalse(driver.mock_calls)

    def test_recorder_guards_and_rejected_bind(self):
        raw = self.event(0x327, 0xFFFFFFFF, error=0x502)
        self.assertEqual(vertex_array_probe_packet(raw, 0)[0],
                         pack("IIQIIQI", 0x02000327, 0xFFFFFFFF, 1, 0x502, 0x0200003C, 0, 0x502))
        with self.assertRaisesRegex(ValueError, "unexpected GLES vertex probe"):
            encode(raw, 1)
        for bad in (raw[:-1], self.event(0x327, 0xFFFFFFFF), self.event(0x327, 1, error=0x502),
                    self.event(43, 15, limit=16), self.event(39, 16, extra=1, limit=16),
                    self.event(0xEF, 16), self.event(0x329, 0xFFFFFFFF),
                    self.event(0x328, 0xFFFFFFFF, 1), self.event(0x329, 1, 1)):
            with self.assertRaises(ValueError):
                vertex_array_probe_packet(bad, 0)
