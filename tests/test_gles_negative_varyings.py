"""Transform feedback varying probes preserve object types and error queries."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream


def packet(key, count, mode, label=None):
    header = struct.pack("<IiQ", key, count, 7 if label else 0)
    if label:
        header += struct.pack("<QQQ", 1, 8, len(label)) + label + bytes(-len(label) & 3)
    return header + struct.pack("<I", mode)


def getter(key, index, capacity=32):
    return struct.pack("<III4Q", key, index, capacity, 1, 2, 3, 4)


class NegativeVaryingTests(unittest.TestCase):
    def prepare(self, data, error, *, live=None, query=None):
        p = Player.__new__(Player)
        p.current = 1
        if query is None:
            query = struct.pack("<IQI", 0x0200003C, 0, error)
        data += struct.pack("<QI", 1, error) if error else bytes(8)
        with patch("gles_play._read", return_value=([data + query], {})):
            p.s = Stream("in-memory")

        def info(program, pname, out):
            self.assertEqual(pname, 0x8C83)
            C.cast(out, C.POINTER(C.c_int))[0] = {21: 1, 24: 0}[program]

        functions = dict(glIsProgram=lambda obj: obj in (21, 24), glIsShader=lambda obj: obj == 22,
                         glGetProgramiv=info, glGetError=lambda: error if live is None else live)
        call = Mock()
        p.ctx = SimpleNamespace(context=1, objects={1: 21, 2: 22, 4: 24, 7: 27}, check=Mock(),
                                binding=lambda key: {0x8C8B: 4}[key],
                                fn=lambda name, *_: functions.get(name, call))
        return p, call

    def test_empty_list_clears_varyings_but_never_uniform_indices(self):
        data = packet(1, 0, 0x8C8C)
        p, call = self.prepare(data, 0)
        p.gl(0xDE)
        call.assert_called_once_with(21, 0, None, 0x8C8C)
        self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0))
        p, call = self.prepare(data, 0)
        with self.assertRaises(ValueError):
            p.gl(0xC4)
        call.assert_not_called()

    def test_rejected_count_passes_no_strings(self):
        for count, mode in ((-1, 0x8C8C), (5, 0x8C8D)):
            p, call = self.prepare(packet(1, count, mode), 0x501)
            p.gl(0xDE)
            call.assert_called_once_with(21, count, None, mode)
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x501))

    def test_deleted_name_shader_and_invalid_mode(self):
        for key, mode, code in ((7, 0x8C8C, 0x501), (2, 0x8C8C, 0x502), (1, 0, 0x500)):
            p, call = self.prepare(packet(key, 1, mode, b"gl_Position"), code)
            p.gl(0xDE)
            obj, count, names, actual = call.call_args.args
            self.assertEqual((obj, count, list(names), actual), (20 + key, 1, [b"gl_Position"], mode))
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, code))

    def test_failed_query_reads_no_output_and_uses_local_buffers(self):
        for key, index in ((7, 0), (1, 1), (4, 0)):
            p, call = self.prepare(getter(key, index), 0x501)
            p.gl(0xC2)
            args = call.call_args.args
            self.assertEqual(args[:3], (20 + key, index, 32))
            self.assertFalse(any(isinstance(arg, int) for arg in args[3:]))
            self.assertEqual(len(args[-1]), 32)
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x501))

    def test_unverified_or_malformed_probes_fail_before_dispatch(self):
        for op, data in ((0xDE, packet(1, -1, 0x8C8C, b"gl_Position")),
                         (0xDE, packet(1, 4, 0x8C8D)), (0xDE, packet(1, 6, 0x8C8D)),
                         (0xDE, packet(1, 1, 0x8C8C)), (0xDE, packet(2, 1, 0x8C8C, b"other")),
                         (0xC2, getter(1, 0)), (0xC2, getter(2, 0)),
                         (0xC2, getter(4, 1)), (0xC2, getter(7, 0, 33))):
            with self.subTest(op=op, data=data):
                p, call = self.prepare(data, 0x501)
                with self.assertRaises(ValueError):
                    p.gl(op)
                call.assert_not_called()

    def test_recorded_and_live_errors_must_agree(self):
        for op, data in ((0xDE, packet(1, -1, 0x8C8C)), (0xC2, getter(1, 1))):
            for opts in (dict(query=b""), dict(query=struct.pack("<IQI", 0x0200003C, 0, 0x502))):
                p, call = self.prepare(data, 0x501, **opts)
                with self.assertRaises(ValueError):
                    p.gl(op)
                call.assert_not_called()
            p, call = self.prepare(data, 0x501, live=0)
            with self.assertRaises(ValueError):
                p.gl(op)
            call.assert_called_once()
