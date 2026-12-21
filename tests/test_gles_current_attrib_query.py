"""The current attribute query returns four components regardless of setter width."""

import ctypes as C
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_coverage import cross_environment
from gles_play import Player, Stream
from gles_record import PTR, encode, pack


class CurrentAttribQueryTests(unittest.TestCase):
    @staticmethod
    def args(values, index=7, pname=0x8626, out=PTR, errors=0, count=4):
        return pack("IIQQQ", index, pname, out, errors, count) + values

    @staticmethod
    def player(args, result):
        player = Player.__new__(Player)
        player.current = 1
        player.s = Stream.__new__(Stream)
        player.s.data, player.s.pos = args, 0
        driver = Mock(side_effect=lambda index, pname, out: C.memmove(out, result, len(result)))
        player.ctx = SimpleNamespace(context=1, check=Mock(), binding=Mock(return_value=8),
                                     fn=Mock(return_value=driver))
        return player

    def test_replay_queries_the_driver_for_all_four_components(self):
        for op, name, payload in (
            (0x4E, "glGetVertexAttribfv", pack("4f", 0, 0, 0, 1)),
            (0x4E, "glGetVertexAttribfv", pack("4f", -5.25, 0.5, 1, 0)),
            (0x4F, "glGetVertexAttribiv", pack("4i", -5, 0, 1, 0)),
        ):
            args = self.args(payload)
            p = self.player(args, payload)
            p.gl(op)
            self.assertEqual(p.s.pos, len(args))
            p.ctx.fn.assert_called_once_with(name, "uup")
            self.assertEqual(p.ctx.fn.return_value.call_args.args[:2], (7, 0x8626))
            p.ctx.check.assert_called_once_with()
            for result in (payload[:12], bytes(16), payload[:-1] + bytes([payload[-1] ^ 1])):
                with self.assertRaisesRegex(ValueError, "result differs"):
                    self.player(args, result).gl(op)

    def test_reject_invalid_queries_before_calling_driver(self):
        for params in (dict(index=8), dict(pname=0x8623), dict(out=0), dict(errors=1),
                       dict(count=1), dict(count=5)):
            p = self.player(self.args(bytes(16), **params), bytes(16))
            with self.assertRaises(ValueError):
                p.gl(0x4E)
            p.ctx.fn.assert_not_called()

    def test_non_current_integer_metadata_retains_scalar_layout(self):
        p = self.player(self.args(pack("I", 3), pname=0x8623, count=1), bytes(4))
        p.gl(0x4F)
        self.assertEqual(p.s.pos, len(p.s.data))
        p.ctx.fn.assert_not_called()
        p.ctx.check.assert_called_once_with()

    def test_recorded_packet_requires_four_values_and_no_errors(self):
        for op in (0x4E, 0x4F):
            for opts in ({}, dict(out=2), dict(pname=0), dict(errors=1), dict(count=3)):
                packet = pack("I", 0x02000000 | op) + self.args(bytes(16), **opts)
                event = pack("II", 0x102, len(packet)) + packet
                error = "invalid current vertex attribute query" if opts else "expected 1 full GLES frames"
                with self.assertRaisesRegex(ValueError, error):
                    encode(event, 1)
                with self.assertRaisesRegex(ValueError, "invalid current vertex attribute size"):
                    encode(pack("II", 0x102, len(packet) - 4) + packet[:-4], 1)

    def test_probe_selection(self):
        prefix = "dEQP-GLES2.functional.state_query.shader.current_vertex_attrib_"
        for suffix in ("initial", "float", "float_to_int"):
            self.assertEqual(cross_environment(prefix + suffix)["MTK_GLES_ATTRIB_QUERY"], "1")
        for case in (prefix + "float_extra", prefix.replace("GLES2", "GLES3") + "float"):
            self.assertNotIn("MTK_GLES_ATTRIB_QUERY", cross_environment(case))
