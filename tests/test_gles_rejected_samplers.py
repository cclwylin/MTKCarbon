"""Rejected sampler commands must reproduce the error without changing the namespace."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream


BAD = 0xFFFFFFFF
PTR = (0x12345678, 0x7FFD)


def words(*xs):
    return struct.pack(f"<{len(xs)}I", *xs)


class RejectedSamplerTests(unittest.TestCase):
    def replay(self, op, params, error, *, query=None, live=None, reject=False):
        p = Player.__new__(Player)
        p.current = 1
        data = words(*params, 1, 0, error)
        data += words(0x0200003C, 0, 0, error) if query is None else query
        with patch("gles_play._read", return_value=([data], {})):
            p.s = Stream("in-memory")
        names = {1: 10, 2: BAD}
        call = Mock()
        functions = {
            "glIsSampler": lambda obj: obj in names.values(),
            "glGetError": Mock(return_value=error if live is None else live),
        }
        p.ctx = SimpleNamespace(context=1, samplers=names.copy(), check=Mock(),
                                binding=lambda key: {0x8B4D: 192}[key],
                                fn=lambda name, *args: functions.get(name, call))
        if reject or live is not None:
            with self.assertRaises(ValueError):
                p.gl(op)
            if reject:
                call.assert_not_called()
        else:
            p.gl(op)
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, error))
            call.assert_called_once()
        self.assertEqual(p.ctx.samplers, names)
        return call.call_args.args if call.called else ()

    def test_negative_count_and_matching_error_query(self):
        args = (BAD, *PTR)
        n, out = self.replay(0xAE, args, 0x501)
        self.assertEqual(n, -1)
        self.assertTrue(C.cast(out, C.c_void_p).value)
        self.assertNotIsInstance(out, int)
        self.assertEqual(self.replay(0xA0, (BAD, 0, 0), 0x501), (-1, None))
        for query in (b"", words(0x0200003C, 0, 0, 0x502), words(0x0200003D, 0, 0, 0x501)):
            self.replay(0xAE, args, 0x501, query=query, reject=True)
        self.replay(0xAE, args, 0x501, live=0)

    def test_bind_limit_and_unused_local_name(self):
        self.assertEqual(self.replay(0x92, (192, 1), 0x501), (192, 10))
        for unit in (191, 193):
            self.replay(0x92, (unit, 1), 0x501, reject=True)
        unit, obj = self.replay(0x92, (1, BAD), 0x502)
        self.assertEqual(unit, 1)
        self.assertNotIn(obj, (0, 10, BAD))
        self.replay(0x92, (1, 1), 0x502, reject=True)

    def test_query_invalid_name_and_parameter(self):
        for op in (0xBE, 0xBF, 0x213, 0x214):
            with self.subTest(op=op):
                key, pname = (BAD, 0x2800) if op < 0x200 else (0x1234, 0x1004)
                obj, param, out = self.replay(op, (key, pname, *PTR), 0x502)
                self.assertNotIn(obj, (0, 10, BAD))
                self.assertEqual(param, pname)
                self.assertNotIsInstance(out, int)
                self.assertEqual(self.replay(op, (1, BAD, *PTR), 0x500)[:2], (10, BAD))
                self.replay(op, (1, 0x2800, *PTR), 0x500, reject=True)

    def test_invalid_scalar_and_vector_values(self):
        for op, raw, expected in ((0xD6, 0xBF800000, -1.0), (0xD8, BAD, -1)):
            self.assertEqual(self.replay(op, (1, 0x2802, raw), 0x500), (10, 0x2802, expected))
            obj, pname, ptr = self.replay(op + 1, (1, 0x2802, *PTR, 1, 0, raw), 0x500)
            self.assertEqual((obj, pname), (10, 0x2802))
            typ = C.c_float if op == 0xD6 else C.c_int
            self.assertEqual(C.cast(ptr, C.POINTER(typ))[0], expected)
        self.assertEqual(self.replay(0xD8, (1, 0x1004, 0), 0x500), (10, 0x1004, 0))
        for op in (0x217, 0x218):
            obj, pname, ptr = self.replay(op, (BAD, 0x1004, *PTR, 4, 0, 0, 0, 0, 0), 0x502)
            self.assertNotIn(obj, (0, 10, BAD))
            self.assertEqual(pname, 0x1004)
            self.assertEqual(C.cast(ptr, C.POINTER(C.c_uint))[:4], [0] * 4)
            self.replay(op, (1, BAD, *PTR, 1, 0, 0), 0x500)
            self.replay(op, (BAD, 0x1004, *PTR, 1, 0, 0), 0x502, reject=True)
        self.replay(0xD9, (1, 0x2802, *PTR, 1, 0, 0x812F), 0x500, reject=True)

    def test_set_unknown_name_and_srgb_decode(self):
        for op, pname, raw in ((0xD6, 0x813A, 0xC47A0000), (0xD7, 0x2802, 0xC47A0000),
                               (0xD8, 0x2802, 0x812F), (0xD9, 0x2802, 0x812F)):
            prefix = (*PTR, 1, 0) if op in (0xD7, 0xD9) else ()
            obj, param, _ = self.replay(op, (BAD, pname, *prefix, raw), 0x502)
            self.assertNotIn(obj, (0, 10, BAD))
            self.assertEqual(param, pname)
            self.replay(op, (BAD, pname, *prefix, 0), 0x502, reject=True)
            value = 0xBF800000 if op in (0xD6, 0xD7) else BAD
            self.replay(op, (1, 0x8A48, *prefix, value), 0x500)
        for op, raw in ((0x217, BAD), (0x218, 0x1100)):
            self.replay(op, (1, 0x8A48, *PTR, 1, 0, raw), 0x500)
            self.replay(op, (BAD, 0x1004, *PTR, 4, 0, 0, 0, 0, 1), 0x502, reject=True)
