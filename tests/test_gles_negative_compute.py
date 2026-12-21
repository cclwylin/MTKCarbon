"""Rejected compute calls must be invalid on the replay driver before submission."""

import ctypes as C
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_coverage import cross_environment
from gles_play import Player, Stream


class NegativeComputeTests(unittest.TestCase):
    def prepare(self, args, error, *, active=True, buffer=False, count=None, query=None, actual=None):
        p = Player.__new__(Player)
        p.current, p.dispatched = 1, False
        p.s = Stream.__new__(Stream)
        p.s.pos = 0
        self.op, fmt = {1: (0xFD, "q"), 3: (0xFC, "III"), 4: (0x41, "IIQQ")}[len(args)]
        data = struct.pack("<" + fmt, *args)
        if self.op != 0x41:
            data += struct.pack("<Q", bool(error) if count is None else count)
        if error:
            data += struct.pack("<I", error)
        self.tail = struct.pack("<IQI", 0x0200003C, 0, error) if query is None else query
        p.s.data = data + self.tail
        self.driver = d = Mock()
        d.glGetError.return_value = error if actual is None else actual
        d.glIsProgram.return_value = True
        d.glGetProgramiv.side_effect = lambda prog, key, ptr: ptr.__setitem__(slice(None), (1, 1, 1))
        d.glGetProgramPipelineiv.side_effect = lambda prog, key, ptr: setattr(ptr._obj, "value", 0)
        d.glGetIntegeri_v.side_effect = lambda key, i, ptr: setattr(ptr._obj, "value", 65535)
        d.glGetBufferParameteri64v.side_effect = lambda target, key, ptr: setattr(ptr._obj, "value", 12)
        self.bindings = {0x8B8D: 70 if active else 0, 0x825A: 0 if active else 80,
                         0x90EF: 90 if buffer else 0}
        p.ctx = SimpleNamespace(context=1, check=Mock(), binding=self.bindings.__getitem__,
                                bound_program=7 if active else 0, objects={7: 70},
                                bound_pipeline=0 if active else 8, pipelines={8: 80},
                                bindings={0x90EE: 9 if buffer else 0}, buffers={9: 90},
                                buffer_sizes={9: 12}, fn=lambda name, *_: getattr(d, name))
        return p

    def replay(self, *args, **kwargs):
        p = self.prepare(*args, **kwargs)
        p.gl(self.op)
        self.assertFalse(p.dispatched)
        self.assertEqual(p.s.data[p.s.pos:], self.tail)
        self.driver.glMapBufferRange.assert_not_called()
        self.driver.glGetError.assert_called_once()

    def test_inactive_compute_pipeline(self):
        for args in ((1, 1, 1), (0,)):
            self.replay(args, 0x502, active=False)
            d = self.driver
            self.assertEqual(d.glGetProgramPipelineiv.call_args.args[:2], (80, 0x91B9))
            dispatch = d.glDispatchCompute if len(args) == 3 else d.glDispatchComputeIndirect
            dispatch.assert_called_once_with(*args)

    def test_each_axis_must_exceed_its_live_limit_by_one(self):
        for i in range(3):
            args = [1, 1, 1]
            args[i] = 65536
            self.replay(args, 0x501)
            self.assertEqual(self.driver.glGetIntegeri_v.call_args.args[:2], (0x91BE, i))
            self.driver.glDispatchCompute.assert_called_once_with(*args)

    def test_signed_offsets_only_for_matching_buffer_state(self):
        for offset, buffer, error in ((0, False, 0x502), (1024, True, 0x502),
                                      (-1, False, 0x501), (13, True, 0x501)):
            self.replay((offset,), error, buffer=buffer)
            self.driver.glDispatchComputeIndirect.assert_called_once_with(offset)
            if buffer:
                query = self.driver.glGetBufferParameteri64v
                self.assertEqual(query.call_args.args[:2], (0x90EE, 0x8764))

    def test_invalid_program_query_reserves_three_values(self):
        self.replay((7, 0x8267, 1, 1), 0x502)
        program, pname, ptr = self.driver.glGetProgramiv.call_args.args
        self.assertEqual((program, pname, C.sizeof(ptr)), (70, 0x8267, 3 * C.sizeof(C.c_int)))
        p = self.prepare((7, 0x8267, 1, 1), 0x502)
        self.driver.glIsProgram.return_value = False
        with self.assertRaises(ValueError):
            p.gl(self.op)
        self.driver.glGetProgramiv.assert_not_called()

    def test_bad_packets_never_authorize_a_dispatch(self):
        for args, error, params in (
            ((1, 1, 1), 0x502, {}), ((65535, 1, 1), 0x501, {}), ((65537, 1, 1), 0x501, {}),
            ((65536, 1, 1), 0x501, dict(count=2)), ((1, 1, 1), 0x502, dict(active=False, query=b"")),
            ((1024,), 0x502, {}), ((0,), 0x502, dict(buffer=True)), ((13,), 0x502, dict(buffer=True)),
            ((-1,), 0x501, dict(query=struct.pack("<IQI", 0x0200003C, 0, 0x502))),
            ((-4,), 0, {}), ((13,), 0, {}), ((65536, 1, 1), 0, {}),
        ):
            with self.subTest(args=args, error=error, params=params):
                p = self.prepare(args, error, **params)
                with self.assertRaises(ValueError):
                    p.gl(self.op)
                self.driver.glDispatchCompute.assert_not_called()
                self.driver.glDispatchComputeIndirect.assert_not_called()
                self.driver.glMapBufferRange.assert_not_called()

    def test_live_binding_capacity_stage_and_driver_error(self):
        for key in (0x8B8D, 0x90EF, 0x8764):
            p = self.prepare((1024,), 0x502, buffer=True)
            if key == 0x8764:
                p.ctx.buffer_sizes[9] = 1036
            else:
                self.bindings[key] = 0
            with self.assertRaises(ValueError):
                p.gl(self.op)
            self.driver.glDispatchComputeIndirect.assert_not_called()
        p = self.prepare((1, 1, 1), 0x502, active=False)
        self.driver.glGetProgramPipelineiv.side_effect = lambda *a: setattr(a[-1]._obj, "value", 70)
        with self.assertRaises(ValueError):
            p.gl(self.op)
        self.driver.glDispatchCompute.assert_not_called()
        p = self.prepare((65536, 1, 1), 0x501, actual=0)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            p.gl(self.op)

    def test_valid_indirect_dispatch_keeps_group_checks(self):
        for x in (1, 65536):
            p = self.prepare((0,), 0, buffer=True)
            data = (C.c_uint * 3)(x, 1, 1)
            self.driver.glMapBufferRange.return_value = C.addressof(data)
            self.driver.glUnmapBuffer.return_value = 1
            if x == 1:
                p.gl(self.op)
                self.driver.glDispatchComputeIndirect.assert_called_once_with(0)
                self.assertTrue(p.dispatched)
                self.assertEqual(p.s.data[p.s.pos:], self.tail)
            else:
                with self.assertRaisesRegex(ValueError, "indirect dispatch dimensions"):
                    p.gl(self.op)
                self.driver.glDispatchComputeIndirect.assert_not_called()

    def test_keep_es32_for_negative_compute_only(self):
        prefix = "dEQP-GLES31.functional.debug.negative_coverage."
        for mode in ("callbacks", "log", "get_error"):
            name = prefix + mode + ".compute.program_not_active"
            self.assertNotIn("MESA_EXTENSION_OVERRIDE", cross_environment(name))
        self.assertIn("MESA_EXTENSION_OVERRIDE", cross_environment("dEQP-GLES31.functional.compute.basic.empty"))
