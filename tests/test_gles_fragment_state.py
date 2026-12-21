"""Replay rejected raster state calls without treating ordinary state as an error."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_coverage import cross_environment
from gles_play import Player, RASTER_OPS, SCALAR, Stream


class FragmentStateTests(unittest.TestCase):
    def prepare(self, op, args, error, *, count=1, query=True, live=None):
        player = Player.__new__(Player)
        player.s = Stream.__new__(Stream)
        player.s.pos = 0
        fmt = SCALAR[op][1].replace("u", "I")
        payload = struct.pack("<" + fmt + "Q", *args, count)
        if count:
            payload += struct.pack("<I", error)
        if query:
            payload += struct.pack("<IQI", 0x0200003C, 0, error)
        player.s.data = payload
        player.current = 1
        self.driver = Mock()
        self.driver.glGetError.return_value = error if live is None else live
        player.ctx = SimpleNamespace(context=1, check=Mock(), binding=Mock(return_value=8),
                                     fn=lambda name, *_: getattr(self.driver, name))
        return player

    def test_negative_extents_and_line_width_are_replayed_as_signed_values(self):
        for op, args in ((96, (0, 0, -1, 0)), (141, (0, 0, 1, -1)), (88, (0.0,)), (88, (-1.0,))):
            with self.subTest(op=op, args=args):
                p = self.prepare(op, args, 0x501)
                p.gl(op)
                getattr(self.driver, "gl" + SCALAR[op][0]).assert_called_once_with(*args)
                self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x501))
                p = self.prepare(op, args, 0x501, live=0)
                with self.assertRaisesRegex(ValueError, "error mismatch"):
                    p.gl(op)

    def test_bad_enum_and_out_of_range_draw_buffer_have_distinct_errors(self):
        bad = 0xFFFFFFFF
        probes = {
            8: (bad,), 9: (0x8006, bad), 10: (bad, 1), 11: (0, 1, bad, 0x301),
            27: (bad,), 34: (bad,), 48: (bad,),
            99: (bad, 0, 1), 100: (0x404, bad, 0, 1), 102: (bad, 0),
            103: (0x1E00, bad, 0x1E01), 104: (0x404, 0x1E00, 0, bad),
            0x13B: (0, 0x8006, bad), 0x13C: (0, bad),
            0x13D: (0, 0, bad, 0x300, 0x301), 0x13E: (0, bad, 1),
        }
        self.assertEqual(set(probes) | {88, 96, 141}, RASTER_OPS)
        for op, args in probes.items():
            with self.subTest(op=op):
                p = self.prepare(op, args, 0x500)
                p.gl(op)
                getattr(self.driver, "gl" + SCALAR[op][0]).assert_called_once_with(*args)
                if op >= 0x13B:
                    for index in (8, bad):
                        valid = tuple(0x8006 if op <= 0x13C else 1 for _ in args[1:])
                        p = self.prepare(op, (index, *valid), 0x501)
                        p.gl(op)
                        p.ctx.binding.assert_called_once_with(0x8824)

    def test_no_dispatch_on_false_or_inconsistent_error(self):
        for op, args, code in (
                (96, (-1, -1, 0, 1), 0x501), (141, (0, 0, 1, 1), 0x501), (88, (1.0,), 0x501),
                (99, (0x201, -1, 0xFFFFFFFF), 0x500), (102, (0x404, 0xFFFFFFFF), 0x500),
                (0x13E, (7, 1, 1), 0x501), (0x13B, (8, 0x8006, 0x8006), 0x500),
                (0x13C, (0, 0xFFFFFFFF), 0x502)):
            p = self.prepare(op, args, code)
            with self.assertRaises(ValueError):
                p.gl(op)
            self.assertFalse(self.driver.mock_calls)
        for opts in (dict(count=2), dict(query=False)):
            p = self.prepare(96, (0, 0, -1, 0), 0x501, **opts)
            with self.assertRaises(ValueError):
                p.gl(96)
            self.assertFalse(self.driver.mock_calls)
        p = self.prepare(96, (0, 0, -1, 0), 0x501)
        p.s.data = p.s.data[:-4] + struct.pack("<I", 0x500)
        with self.assertRaises(ValueError):
            p.gl(96)
        self.assertFalse(self.driver.mock_calls)

    def test_positive_call_needs_no_error_query(self):
        p = self.prepare(96, (-1, 0, 7, 3), 0, count=0, query=False)
        p.gl(96)
        self.driver.glScissor.assert_called_once_with(-1, 0, 7, 3)
        self.driver.glGetError.assert_not_called()

    def test_only_targeted_debug_cases_use_fragment_probe(self):
        for mode in ("callbacks", "log", "get_error"):
            prefix = f"dEQP-GLES31.functional.debug.negative_coverage.{mode}.fragment."
            for name in ("scissor", "stencil_op_separate", "blend_equationi", "blend_funci",
                         "blend_func_separatei", "fence_sync", "delete_queries"):
                env = cross_environment(prefix + name)
                self.assertEqual(env["MTK_GLES_FRAGMENT_PROBE"], "1")
                self.assertEqual("MESA_EXTENSION_OVERRIDE" in env,
                                 name not in ("blend_funci", "blend_func_separatei"))
            for name in (prefix + "viewport_extra", prefix + "blend_func_bad",
                         prefix.replace(".fragment.", ".shader.") + "scissor"):
                self.assertNotIn("MTK_GLES_FRAGMENT_PROBE", cross_environment(name))
