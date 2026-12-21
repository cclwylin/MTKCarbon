"""Negative uniform uploads must reproduce GL errors without publishing writes."""

import ctypes as C
import struct
import unittest
from unittest.mock import Mock, patch

from gles_play import Context, Player, Stream


def words(*values):
    return struct.pack(f"<{len(values)}I", *(v & 0xFFFFFFFF for v in values))


ERROR = 0x502
QUERY = words(0x0200003C, 0, 0, ERROR)


class RejectedUniformTests(unittest.TestCase):
    def prepare(self, payload, *, bound=True, live=ERROR, query=QUERY, record=(1, 0, ERROR)):
        p = Player.__new__(Player)
        c = p.ctx = Context.__new__(Context)
        p.current = c.context = 1
        c.objects, c.bound_program = {1: 21}, int(bound)
        c.active_programs, c.bound_pipeline = {}, 0
        c.uniform_names, c.uniform_locations = {(1, 0): b"vec4_v"}, {(1, 0): 7}
        c.uniform_writes = {21: {7: ("f", b"prior")}}
        c.check = Mock()
        c.binding = lambda pname: {0x8B8D: 21 if bound else 0}[pname]
        packet = payload + words(*record) + query
        with patch("gles_play._read", return_value=([packet], {})):
            p.s = Stream("in-memory")

        def indices(program, count, names, index):
            self.assertEqual((program, count, names[0]), (21, 1, b"vec4_v"))
            C.cast(index, C.POINTER(C.c_uint))[0] = 3

        def info(program, count, indices, param, out):
            self.assertEqual((program, count, C.cast(indices, C.POINTER(C.c_uint))[0]), (21, 1, 3))
            C.cast(out, C.POINTER(C.c_int))[0] = {0x8A38: 1, 0x8A37: 0x8B52}[param]

        functions = dict(glGetUniformIndices=indices, glGetActiveUniformsiv=info, glGetError=lambda: live)
        upload = Mock()
        c.fn = lambda name, *_: functions.get(name, upload)
        self.addCleanup(self.assertEqual, c.uniform_writes, {21: {7: ("f", b"prior")}})
        return p, upload

    def test_program_and_signed_location(self):
        for bound, loc in ((False, -1), (True, -2)):
            for op, data in ((0x6F, words(0)), (0x79, words(0, 0, 0)), (0xDF, words(0)),
                             (0xE6, words(1, 7, 0, 4, 0) + bytes(16)),
                             (0xE8, words(1, 0, 7, 0, 6, 0) + bytes(24))):
                with self.subTest(op=op, loc=loc):
                    p, upload = self.prepare(words(loc) + data, bound=bound)
                    p.gl(op)
                    upload.assert_called_once()
                    self.assertEqual(upload.call_args.args[0], loc)
                    self.assertEqual(p.s.take(16), QUERY)
                    self.assertFalse(p.s.ready())
                    p, upload = self.prepare(words(loc) + data, bound=not bound)
                    with self.assertRaises(ValueError):
                        p.gl(op)
                    upload.assert_not_called()

    def test_inactive_location_is_a_valid_noop_with_program(self):
        query = words(0x0200003C, 0, 0, 0)
        p, upload = self.prepare(words(-1, 0), record=(0, 0), query=query, live=0)
        p.gl(0x6F)
        upload.assert_called_once_with(-1, 0.0)
        self.assertEqual(p.s.take(16), query)

    def test_mismatched_current_program_fails_before_dispatch(self):
        p, upload = self.prepare(words(-2, 0))
        p.ctx.binding = lambda pname: 22
        with self.assertRaises(ValueError):
            p.gl(0x6F)
        upload.assert_not_called()

    def test_validate_type_and_count_at_translated_location(self):
        for op, payload in ((0x6F, words(0, 0)), (0x7D, words(0, 0, 0, 0, 0)),
                            (0x7C, words(0, 2, 7, 0, 8, 0) + bytes(32))):
            p, upload = self.prepare(payload)
            p.gl(op)
            upload.assert_called_once()
            self.assertEqual(upload.call_args.args[0], 7)
            self.assertEqual(p.s.take(16), QUERY)
        for op, payload in ((0x7B, words(0, 0, 0, 0, 0)), (0x6F, words(9, 0)),
                            (0x7C, words(0, 1, 7, 0, 4, 0) + bytes(16))):
            p, upload = self.prepare(payload)
            with self.assertRaises(ValueError):
                p.gl(op)
            upload.assert_not_called()

    def test_malformed_error_records_and_nonzero_values_fail_before_dispatch(self):
        for options in (dict(query=b""), dict(query=words(0x0200003C, 0, 0, 0x501)),
                        dict(record=(2, 0, ERROR)), dict(record=(1, 0, 0x501))):
            p, upload = self.prepare(words(-2, 0), **options)
            with self.assertRaises(ValueError):
                p.gl(0x6F)
            upload.assert_not_called()
        for op, payload in ((0x6F, words(-2, 1)), (0x70, words(-2, 1, 7, 0, 1, 0, 1)),
                            (0x70, words(-2, 2, 7, 0, 2, 0, 0, 0)),
                            (0x7F, words(-2, 1, 1, 7, 0, 4, 0, 0, 0, 0, 0)),
                            (0x7F, words(-2, 1, 0, 7, 0, 4, 0, 0, 0, 0, 1))):
            p, upload = self.prepare(payload)
            with self.assertRaises(ValueError):
                p.gl(op)
            upload.assert_not_called()

    def test_live_error_must_match_both_records(self):
        for actual in (0, 0x501):
            p, upload = self.prepare(words(-2, 0), live=actual)
            with self.assertRaises(ValueError):
                p.gl(0x6F)
            upload.assert_called_once_with(-2, 0.0)
