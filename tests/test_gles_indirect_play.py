"""Rejected indirect commands must reach the driver without reading invalid memory."""

import ctypes
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gles_play import Player, Stream


class RejectedIndirectDraw(unittest.TestCase):
    def prepare(self, offset=1, *, mode=4, kind=0x1403, error=0x501, capacity=21,
                vao=1, command=3, query=None, live_error=None, live_capacity=None):
        player = Player.__new__(Player)
        player.indirect_errors = 0
        draw = Mock()
        get_error = Mock(return_value=error if live_error is None else live_error)

        def integer(key, ptr):
            ptr._obj.value = {0x8F43: 30 if command else 0, 0x85B5: 10 if vao else 0}[key]

        def size(target, key, ptr):
            self.assertEqual((target, key), (0x8F3F, 0x8764))
            ptr._obj.value = capacity if live_capacity is None else live_capacity

        functions = {"glGetIntegerv": integer, "glGetBufferParameteri64v": size,
                     "glDrawElementsIndirect": draw, "glDrawArraysIndirect": draw,
                     "glGetError": get_error}
        player.ctx = SimpleNamespace(bound_program=1, objects={1: 11}, vao=vao, vaos={1: 10},
                                     bindings={0x8F3F: command, 0x8893: 2 if kind else 0},
                                     buffers={3: 30}, buffer_sizes={3: capacity}, check=Mock(),
                                     fn=lambda name, *args: functions[name])
        args = struct.pack("<I", mode) + (struct.pack("<I", kind) if kind else b"")
        check = struct.pack("<IQI", 0x0200003C, 0, error) if query is None else query
        packet = args + struct.pack("<QQI", offset, 1, error) + check
        with patch("gles_play._read", return_value=([packet], {})):
            player.s = Stream("in-memory")
        return player, draw

    def test_replay_exact_offset_and_compare_the_driver_error(self):
        for offset, capacity, error in (
            (1, 21, 0x501), (2, 22, 0x501), (3, 23, 0x501),
            (4, 20, 0x502), (20, 20, 0x502), (0x7FFFFFFC, 20, 0x502), (0xFFFFFFFC, 20, 0x502),
        ):
            with self.subTest(offset=offset):
                p, draw = self.prepare(offset, capacity=capacity, error=error)
                p.draw(0xFF)
                draw.assert_called_once_with(4, 0x1403, offset)
                p.ctx.check.assert_called_once()
                self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, error))
                self.assertEqual(p.indirect_errors, 1)

    def test_invalid_enum_and_default_vao(self):
        for mode, kind, vao, error in ((0x123, 0, 1, 0x500), (0x123, 0x1403, 1, 0x500),
                                       (4, 0x123, 1, 0x500), (4, 0x1403, 0, 0x502)):
            p, draw = self.prepare(0, capacity=20 if kind else 16, mode=mode, kind=kind, vao=vao, error=error)
            p.draw(0xFF if kind else 0xFE)
            draw.assert_called_once_with(*((mode, kind, 0) if kind else (mode, 0)))

    def test_no_client_command_address_reaches_the_driver(self):
        p, draw = self.prepare(0x123456781234, command=0, error=0x502)
        p.draw(0xFF)
        pointer = draw.call_args.args[-1]
        self.assertIsInstance(pointer, ctypes.Array)
        self.assertEqual(bytes(pointer), bytes(20))

    def test_inconsistent_query_or_state_cannot_authorize_submission(self):
        for args in (dict(offset=0, capacity=20), dict(error=0x502), dict(query=b""),
                     dict(query=struct.pack("<IQI", 0x0200003C, 0, 0x502)), dict(live_capacity=20),
                     dict(mode=0x123), dict(offset=0xFFFFFFFFFFFFFFFC, capacity=20, error=0x502)):
            with self.subTest(args=args):
                p, draw = self.prepare(**args)
                with self.assertRaises(ValueError):
                    p.draw(0xFF)
                draw.assert_not_called()

    def test_live_success_does_not_confirm_recorded_error(self):
        p, draw = self.prepare(live_error=0)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            p.draw(0xFF)
        draw.assert_called_once()
        self.assertEqual(p.indirect_errors, 0)
