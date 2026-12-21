"""Rejected resource queries must match the live object, program bounds and GL error."""

import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_state_blocks import INVALID, PROBES, active_query_packet


class ActiveResourceTests(unittest.TestCase):
    def capture(self, op, key, index, arg, error, indices=(), result=0, mode=None):
        event = struct.pack("<11I", 0x11F, op, key, index, arg,
                            *indices, *([0] * (3 - len(indices))), result, 0x10A, error)
        raw, offset = active_query_packet(event, 0, mode or PROBES[op], 0x10000)
        self.assertEqual(offset, len(event))
        return raw

    def prepare(self, raw, error, active=1):
        p = Player.__new__(Player)
        p.s = Stream.__new__(Stream)
        p.s.data, p.s.pos = raw, 4
        p.current = 1
        self.driver = Mock()
        self.driver.glIsShader.side_effect = lambda obj: obj == 10
        self.driver.glIsProgram.side_effect = lambda obj: obj == 20
        self.driver.glGetError.return_value = error
        self.driver.glGetProgramiv.side_effect = lambda obj, param, out: setattr(out._obj, "value", active)
        p.ctx = SimpleNamespace(context=1, objects={1: 10, 2: 20}, check=Mock(),
                                fn=lambda name, *_: getattr(self.driver, name))
        return p

    def test_rejected_query_roundtrip_and_driver_error(self):
        for op, key, index, arg, error, indices, active in (
            (0x36, 2, 1, 32, 0x501, (), 1),
            (0x37, INVALID, 0, 0, 0x501, (), 1),
            (0xB1, 1, 1, 0x8A3F, 0x502, (), 1),
            (0xB2, 2, 0, INVALID, 0x500, (), 1),
            (0xB3, 2, 3, 0x8A37, 0x501, (1, 4, 1), 4),
            (0xC4, 1, 1, 0, 0x502, (), 1),
        ):
            with self.subTest(op=op):
                raw = self.capture(op, key, index, arg, error, indices)
                p = self.prepare(raw, error, active)
                p.gl(op)
                self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, error))
                self.driver.glGetError.assert_called_once_with()
                for damaged, actual in ((raw[:-4], error), (raw, 0)):
                    with self.assertRaises(ValueError):
                        self.prepare(damaged, actual, active).gl(op)

    def test_live_type_count_and_captured_pointers(self):
        raw = self.capture(0x36, 2, 1, 32, 0x501)
        for packet, count in ((raw, 2), (raw[:4] + struct.pack("<I", 1) + raw[8:], 1),
                              (raw[:16] + bytes(8) + raw[24:], 1)):
            with self.assertRaises(ValueError):
                self.prepare(packet, 0x501, count).gl(0x36)
            self.driver.glGetActiveAttrib.assert_not_called()

    def test_successful_boundary_control_preserves_first_uniform_type(self):
        raw = self.capture(0xB3, 2, 3, 0x8A37, 0, (1, 3, 1), 0x8B52)
        def query(obj, n, indices, param, out):
            self.assertEqual((obj, n, list(indices), param), (20, 3, [1, 3, 1], 0x8A37))
            out[:] = (0x8B52, 0x8DC8, 0x8B52)
        p = self.prepare(raw, 0)
        self.driver.glGetActiveUniformsiv.side_effect = query
        p.gl(0xB3)
        self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0))
        with self.assertRaises(ValueError):
            self.prepare(raw, 0).gl(0xB3)

    def test_malformed_events(self):
        for args in ((0xB3, 2, 3, 0x8A37, 0x501, (1, 3, 1)),
                     (0xB1, 2, 1, 0xFFFFFFFF, 0x501), (0x37, INVALID, 0, 0, 0x502),
                     (0x36, 2, 1, 32, 0x501, (), 0, "get_active_uniform")):
            with self.assertRaises(ValueError):
                self.capture(*args)
        with self.assertRaises(ValueError):
            active_query_packet(bytes(40), 0, "get_active_uniform", 1)
