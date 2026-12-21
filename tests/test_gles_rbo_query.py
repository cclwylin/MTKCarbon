"""Renderbuffer queries must match live scalar state and never count as frames."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_coverage import cross_environment
from gles_play import Context, Player, Stream
from gles_record import PTR, encode


class RenderbufferQueryTests(unittest.TestCase):
    def setUp(self):
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.p.s = Stream.__new__(Stream)
        self.driver = Mock()
        self.p.ctx = SimpleNamespace(context=1, check=Mock(), fn=lambda name, *_: getattr(self.driver, name))

    @staticmethod
    def query(pname=0x8D42, value=0, target=0x8D41, out=PTR, errors=0, count=1):
        return struct.pack("<IIQQQi", target, pname, out, errors, count, value)

    @staticmethod
    def record(payload):
        return encode(struct.pack("<III", 0x102, 4 + len(payload), 0x02000042) + payload, 1)

    def call(self, op, payload):
        self.p.s.data = payload + struct.pack("<I", 0x0200003C)
        self.p.s.pos = 0
        self.p.gl(op)
        self.assertEqual(self.p.s.get(), 0x0200003C)

    def test_driver_value_is_checked_even_when_zero(self):
        for key, expected in ((0x8D42, 0), (0x8D43, 29), (0x8D44, 0x8056), (0x8CAB, 4),
                              *zip(range(0x8D50, 0x8D56), (5, 6, 5, 0, 16, 8))):
            def write(target, pname, output):
                self.assertEqual((target, pname), (0x8D41, key))
                output._obj.value = expected

            self.driver.glGetRenderbufferParameteriv.side_effect = write
            raw = self.query(key, expected)
            self.call(0x42, raw)
            with self.assertRaisesRegex(ValueError, "differs"):
                self.call(0x42, self.query(key, expected + 1))
            with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
                self.record(raw)
        self.driver.glGetRenderbufferParameteriv.side_effect = None
        with self.assertRaisesRegex(ValueError, "differs"):
            self.call(0x42, self.query())

    def test_matching_scalar_with_driver_error_is_rejected(self):
        self.p.ctx.check = lambda: Context.check(self.p.ctx)
        self.driver.glGetRenderbufferParameteriv.side_effect = (
            lambda target, pname, output: setattr(output._obj, "value", 29))
        self.driver.glGetError.return_value = 0x502
        with self.assertRaisesRegex(ValueError, "returned error 0x502"):
            self.call(0x42, self.query(value=29))
        self.driver.glGetError.assert_called_once_with()

    def test_invalid_scalars_never_reach_driver(self):
        for kwargs in (dict(pname=0x8D45), dict(target=0x8D40), dict(out=0),
                       dict(errors=1), dict(count=2), dict(value=-1)):
            raw = self.query(**kwargs)
            with self.assertRaises(ValueError):
                self.call(0x42, raw)
            with self.assertRaisesRegex(ValueError, "renderbuffer query"):
                self.record(raw)
        self.assertFalse(self.driver.mock_calls)
        with self.assertRaisesRegex(ValueError, "renderbuffer query size"):
            self.record(self.query()[:-4])

    def test_zero_storage_dimensions_are_legal(self):
        self.driver.glGetError.return_value = 0
        for w, h in ((0, 29), (29, 0), (0, 0)):
            self.call(0x5E, struct.pack("<IIiiQ", 0x8D41, 0x8056, w, h, 0))
            self.driver.glRenderbufferStorage.assert_called_with(0x8D41, 0x8056, w, h)
        self.driver.glRenderbufferStorage.reset_mock()
        for w, h in ((-1, 0), (0, 4097)):
            with self.assertRaisesRegex(ValueError, "renderbuffer extent"):
                self.call(0x5E, struct.pack("<IIiiQ", 0x8D41, 0x8056, w, h, 0))
        self.driver.glRenderbufferStorage.assert_not_called()

    def test_only_the_four_dedicated_cases_record_scalars(self):
        prefix = "dEQP-GLES2.functional.state_query.rbo.renderbuffer_"
        for suffix in ("component_size_color", "component_size_depth", "size", "internal_format"):
            self.assertEqual(cross_environment(prefix + suffix)["MTK_GLES_RBO_QUERY"], "1")
        for name in (prefix + "size_extra", prefix.replace("GLES2", "GLES3") + "size"):
            self.assertNotIn("MTK_GLES_RBO_QUERY", cross_environment(name))
