"""Check scalar GLES query decoding and application-to-Mesa object translation."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream


class ScalarQueryTests(unittest.TestCase):
    def setUp(self):
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.ctx = self.p.ctx = SimpleNamespace(
            context=1,
            check=Mock(),
            buffers={5: 71},
            samplers={6: 99},
            bindings={0x8892: 5},
            feedback_slots={(3, 1): (5, 50)},
            binding={0x8E25: 3, 0x8C8B: 4, 0x8A2F: 8}.__getitem__,
        )

    def query(self, op, first, second, recorded, live, count=1, token=9, errors=0):
        data = struct.pack("<IIQQQ", first, second, token, errors, count)
        data += recorded + struct.pack("<I", 0x0200003C)
        with patch("gles_play._read", return_value=([data], {})):
            self.p.s = Stream("mock")

        def write(target, pname, ptr):
            self.assertEqual(C.sizeof(ptr._obj), len(live))
            C.memmove(ptr, live, len(live))

        self.call = Mock(side_effect=write)
        self.ctx.fn = Mock(return_value=self.call)
        self.p.gl(op)
        self.assertEqual(self.p.s.get(), 0x0200003C)

    def test_buffer_names_and_deleted_reference(self):
        self.query(0xB9, 0x8A28, 0, struct.pack("<I", 5), struct.pack("<I", 71))
        self.ctx.buffers.clear()
        self.query(0xB9, 0x8C8F, 1, struct.pack("<I", 5), struct.pack("<I", 50))
        with self.assertRaisesRegex(ValueError, "unknown indexed"):
            self.query(0xB9, 0x8A28, 0, struct.pack("<I", 5), bytes(4))

    def test_return_widths_and_values(self):
        for op, first, second, fmt, value, name in (
            (0xB7, 0x8A29, 1, "q", 2**35, "glGetInteger64i_v"),
            (0x3B, 0x8892, 0x8764, "i", 81, "glGetBufferParameteriv"),
            (0xB4, 0x8892, 0x8764, "q", 2**36, "glGetBufferParameteri64v"),
            (0xBF, 6, 0x2802, "i", 0x2901, "glGetSamplerParameteriv"),
            (0xBE, 6, 0x813A, "f", -5.25, "glGetSamplerParameterfv"),
        ):
            data = struct.pack("<" + fmt, value)
            self.query(op, first, second, data, data)
            self.ctx.fn.assert_called_once_with(name, "uup")
            self.assertEqual(
                self.call.call_args.args[:2], (99 if first == 6 else first, second)
            )
            with self.assertRaisesRegex(ValueError, "differs"):
                self.query(op, first, second, data, bytes(len(data)))

    def test_reject_invalid_before_dispatch(self):
        for op, first, second, options in (
            (0xBF, 6, 0x1004, {}),
            (0xBF, 10, 0x2802, {}),
            (0xB9, 0x8A28, 8, {}),
            (0xB7, 0x8C85, 4, {}),
            (0x3B, 0x8892, 0x8764, {"token": 0}),
            (0x3B, 0x8892, 0x8764, {"errors": 1}),
            (0x3B, 0x8892, 0x8764, {"count": 2}),
        ):
            with self.assertRaises(ValueError):
                self.query(op, first, second, bytes(8), bytes(8), **options)
            self.ctx.fn.assert_not_called()
