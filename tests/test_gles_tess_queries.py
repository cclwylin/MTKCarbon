"""Tessellation error probes replay the call and verify both recorded errors."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


def error_tail(code):
    return struct.pack("<IIQI", code, 0x0200003C, 0, code)


def program(pname=0x8E75, key=1, ptr=9, errors=1):
    return struct.pack("<IIQQ", key, pname, ptr, errors)


def patch(pname=0x8E72, value=0, errors=1):
    return struct.pack("<IiQ", pname, value, errors)


class TessellationQueries(unittest.TestCase):
    def setup_call(self, data, error):
        player = Player.__new__(Player)
        player.current = 1
        player.s = Stream.__new__(Stream)
        player.s.data, player.s.pos = data, 0
        self.call = Mock()
        self.limit = Mock(return_value=32)
        dispatch = {
            ("glIsProgram", "u", C.c_ubyte): lambda name: name == 73,
            ("glGetProgramiv", "uup", None): self.call,
            ("glPatchParameteri", "ui", None): self.call,
            ("glGetError", "", C.c_uint): lambda: error,
        }
        player.ctx = SimpleNamespace(
            context=1, objects={1: 73, 2: 81}, binding=self.limit, check=Mock(),
            fn=lambda *signature: dispatch[signature],
        )
        return player

    def test_missing_tessellation_stages_have_no_output_array(self):
        for pname in range(0x8E75, 0x8E7A):
            p = self.setup_call(program(pname) + error_tail(0x502), 0x502)
            p.gl(0x41)
            self.call.assert_called_once()
            name, target, output = self.call.call_args.args
            self.assertEqual((name, target), (73, pname))
            self.assertIsInstance(output._obj, C.c_int)
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x502))

    def test_reject_bad_program_or_error_payload_before_query(self):
        for header in (program(key=2), program(key=3), program(ptr=0), program(errors=2),
                       program(0x8E74), program(0x8E7A)):
            p = self.setup_call(header + error_tail(0x502), 0x502)
            with self.assertRaises(ValueError):
                p.gl(0x41)
            self.call.assert_not_called()

    def test_patch_parameter_errors_and_live_limit(self):
        for pname, value, error in ((0xFFFFFFFF, 1, 0x500), (0x8E72, 0, 0x501),
                                    (0x8E72, 33, 0x501)):
            p = self.setup_call(patch(pname, value) + error_tail(error), error)
            p.gl(0x212)
            self.call.assert_called_once_with(pname, value)
            self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, error))
            if value == 33:
                self.limit.assert_called_once_with(0x8E7D)

        for header in (patch(value=32), patch(value=34), patch(value=1), patch(0x8E7D),
                       patch(errors=2), patch(0xFFFFFFFF, 0)):
            p = self.setup_call(header + error_tail(0x501), 0x501)
            with self.assertRaises(ValueError):
                p.gl(0x212)
            self.call.assert_not_called()

    def test_max_patch_vertices_is_compared_to_mesa(self):
        def query(ptr=9, errors=0, length=1, value=32):
            return struct.pack("<IQQQi", 0x8E7D, ptr, errors, length, value)

        p = self.setup_call(query(), 0)
        p.gl(0x3F)
        self.limit.assert_called_once_with(0x8E7D)
        for packet in (query(ptr=0), query(errors=1), query(length=2), query(value=31)):
            with self.assertRaises(ValueError):
                self.setup_call(packet, 0).gl(0x3F)

    def test_inline_error_geterror_and_real_driver_must_agree(self):
        for op, header, expected in ((0x41, program(), 0x502), (0x212, patch(), 0x501)):
            good = error_tail(expected)
            for tail in (error_tail(0x500), good[:4], good[:-4] + bytes(4),
                         good[:8] + struct.pack("<Q", 1) + good[-4:]):
                p = self.setup_call(header + tail, expected)
                with self.assertRaises(ValueError):
                    p.gl(op)
                self.call.assert_not_called()
            p = self.setup_call(header + good, 0)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                p.gl(op)
            self.call.assert_called_once()
