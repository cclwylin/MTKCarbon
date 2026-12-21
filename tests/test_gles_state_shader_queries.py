"""Negative shader state queries must reproduce the recorded driver errors."""

import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import PTR, shader_state_packet

INVALID = 0xFFFFFFFF


def event(op, obj, param, kind, error):
    return struct.pack("<7I", 0x11D, op, obj, param, kind, 0x10A, error)


def setup(payload, error):
    player = Player.__new__(Player)
    player.s = Stream.__new__(Stream)
    player.s.data, player.s.pos = payload, 0
    player.current = 1
    invoke = Mock()
    query = {"glIsProgram": lambda x: x == 20, "glIsShader": lambda x: x == 10,
             "glGetError": lambda: error}
    player.ctx = SimpleNamespace(context=1, objects={1: 10, 2: 20}, check=Mock(),
                                 fn=lambda name, *args: query.get(name, invoke))
    return player, invoke


class ShaderStateQueries(unittest.TestCase):
    def test_all_queries_keep_outputs_absent_and_match_live_errors(self):
        for op, key, arg, kind, expected in (
            (0x38, INVALID, 1, 0, 0x501), (0x38, 1, 1, 1, 0x502), (0x38, 2, INVALID, 2, 0x501),
            (0x40, 1, 1, 1, 0x502), (0x41, 2, INVALID, 2, 0x500), (0x41, 1, 0x8B82, 1, 0x502),
            (0x43, INVALID, 128, 0, 0x501), (0x44, INVALID, 0x8DF1, 0, 0x500),
            (0x44, 0x8B31, INVALID, 0, 0x500), (0x45, 1, INVALID, 1, 0x501),
            (0x46, 1, INVALID, 1, 0x500), (0x46, INVALID, 0x8B4F, 0, 0x501),
        ):
            with self.subTest(op=op, key=key):
                packet, end = shader_state_packet(event(op, key, arg, kind, expected), 0)
                self.assertEqual(end, 28)
                pointers = struct.pack("<Q", PTR) * (1 if op in (0x41, 0x46) else 2)
                self.assertEqual(packet, struct.pack("<3I", 0x02000000 | op, key, arg) + pointers +
                                 struct.pack("<QIIQI", 1, expected, 0x0200003C, 0, expected))
                p, fn = setup(packet[4:], expected)
                p.gl(op)
                self.assertEqual(fn.call_args.args[0], {1: 10, 2: 20}.get(key, key))
                self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, expected))
                self.assertEqual(p.s.pos, len(p.s.data))
                p, _ = setup(packet[4:], 0)
                with self.assertRaisesRegex(ValueError, "error mismatch"):
                    p.gl(op)

    def test_reject_malformed_events(self):
        valid = event(0x43, 2, 128, 2, 0x502)
        for data in (valid[:-1], valid[:-8] + bytes(8), event(0x38, 1, 128, 1, 0x502),
                     event(0x46, 1, INVALID, 1, 0x502), event(0x44, 0x8B31, 0x8DF1, 0, 0x500),
                     event(0x45, 1, 1, 1, 0x501), event(0x43, 1, 128, 0, 0x501)):
            with self.assertRaises(ValueError):
                shader_state_packet(data, 0)

    def test_validate_object_type_pointers_and_query_before_dispatch(self):
        packet, _ = shader_state_packet(event(0x43, 2, 128, 2, 0x502), 0)
        data = packet[4:]
        for offset, replacement in ((0, 1), (0, 3), (4, 129), (8, 0), (16, 0), (24, 2),
                                    (32, 0x501), (36, 0), (48, 0x500)):
            buf = bytearray(data)
            struct.pack_into("<I", buf, offset, replacement)
            p, fn = setup(buf, 0x502)
            with self.assertRaises(ValueError):
                p.gl(0x43)
            fn.assert_not_called()
