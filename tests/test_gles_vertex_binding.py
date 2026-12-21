"""Replay GLES 3.1 vertex bindings without a graphics context."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream


class VertexBindingTests(unittest.TestCase):
    def replay(self, op, payload, *, vao=2, errors=(), actual=0):
        self.call = Mock()
        get_error = Mock(return_value=actual)
        player = Player.__new__(Player)
        player.current = 1
        self.ctx = player.ctx = SimpleNamespace(
            context=1, check=Mock(), vao=vao, split_vaos=set(), buffers={1: 91},
            fn=Mock(side_effect=lambda name, *args: get_error if name == "glGetError" else self.call),
        )
        wire = payload + struct.pack("<Q" + "I" * len(errors), len(errors), *errors)
        tail = struct.pack("<IQI", 0x0200003C, 0, errors[0] if errors else 0)
        with patch("gles_play._read", return_value=([wire + tail], {})):
            player.s = Stream("in-memory")
        player.gl(op)
        self.assertEqual(player.s.take(len(tail)), tail)

    def test_split_binding_calls_remap_buffers_and_preserve_zero_stride(self):
        for op, name, fmt, wire, args in (
            (0xF9, "glBindVertexBuffer", "uuqi", "IIqi", (3, 1, 38400, 0)),
            (0x136, "glVertexAttribBinding", "uu", "II", (1, 3)),
            (0x137, "glVertexAttribFormat", "uiubu", "IiIII", (1, 4, 0x1401, 1, 16)),
            (0x138, "glVertexAttribIFormat", "uiuu", "IiII", (1, 4, 0x1404, 8)),
            (0x139, "glVertexBindingDivisor", "uu", "II", (3, 1)),
        ):
            with self.subTest(name=name):
                self.replay(op, struct.pack("<" + wire, *args))
                self.ctx.fn.assert_any_call(name, fmt)
                self.call.assert_called_once_with(*((3, 91, 38400, 0) if op == 0xF9 else args))
                self.assertEqual(self.ctx.split_vaos, {2})

    def test_invalid_parameters_preserve_signed_values_and_vao_state(self):
        for offset, stride in ((-20, 0), (0, -20)):
            self.replay(0xF9, struct.pack("<IIqi", 0, 1, offset, stride),
                        errors=(0x501,), actual=0x501)
            self.call.assert_called_once_with(0, 91, offset, stride)
            self.assertFalse(self.ctx.split_vaos)
        self.replay(0x136, struct.pack("<II", 0, 0), vao=0, errors=(0x502,), actual=0x502)
        self.call.assert_called_once_with(0, 0)
        self.assertFalse(self.ctx.split_vaos)

    def test_invalid_or_mismatching_errors_are_rejected(self):
        for errors, actual in (((0x501,), 0), ((0x501,), 0x502), ((0x500,), 0x500),
                               ((0x501, 0x501), 0x501), ((), 0x501)):
            with self.subTest(errors=errors, actual=actual), self.assertRaises(ValueError):
                self.replay(0xF9, struct.pack("<IIqi", 0, 1, -20, 0), errors=errors, actual=actual)
        with self.assertRaises(ValueError):
            self.replay(0x136, struct.pack("<II", 0, 0), vao=0, actual=0x502)
