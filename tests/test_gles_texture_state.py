"""Failed GLES texture calls must match the driver and preserve replay state."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import encode


class TextureStateProbe(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.driver = Mock()
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1, fbos={}, rbos={}, textures={7: 91}, check=Mock(), binding={0x8B4D: 32}.__getitem__,
            unpack_alignment=4, unpack_offsets={0xCF2},
            fn=lambda name, *_: getattr(self.driver, name),
        )

    def probe(self, op, args, error, *, count=1, query=None, actual=None):
        s = self.player.s = Stream.__new__(Stream)
        s.pos = 0
        s.data = args + struct.pack("<QI", count, error)
        s.data += struct.pack("<IQI", 0x0200003C, 0, error if query is None else query)
        self.driver.glGetError.return_value = error if actual is None else actual
        self.player.gl(op)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, error))
        self.assertEqual(self.ctx.textures, {7: 91})

    def test_texture_parameter_type_and_width(self):
        for op, name, kind, value in (
            (106, "glTexParameterf", "f", -1.0), (108, "glTexParameteri", "i", -1),
            (107, "glTexParameterfv", "f", -1.0), (109, "glTexParameteriv", "i", -1),
            (0x219, "glTexParameterIiv", "i", -1), (0x21A, "glTexParameterIuiv", "I", 0x1100),
        ):
            with self.subTest(op=op):
                scalar = op in (106, 108)
                args = struct.pack("<II", 0xDE1, 0x8A48)
                payload = struct.pack("<" + kind, value)
                self.probe(op, args + (b"" if scalar else struct.pack("<QQ", 7, 1)) + payload, 0x500)
                target, pname, actual = getattr(self.driver, name).call_args.args
                self.assertEqual((target, pname), (0xDE1, 0x8A48))
                self.assertEqual(actual if scalar else actual.raw[:4], value if scalar else payload)
        border = struct.pack("<IIQQ4f", 0x9100, 0x1004, 1, 4, 1, 2, 3, 4)
        self.probe(107, border, 0x500)
        self.assertEqual(self.driver.glTexParameterfv.call_args.args[2].raw, border[-16:])
        for pname, token, n in ((0x1004, 1, 1), (0x2800, 1, 4), (0x2801, 0, 1)):
            with self.assertRaisesRegex(ValueError, "texture parameter"):
                self.probe(109, struct.pack("<IIQQ", 0x9100, pname, token, n) + bytes(n * 4), 0x500)

    def test_texture_parameter_checks_semantics_and_live_error(self):
        self.probe(108, struct.pack("<IIi", 0xDE1, 0x813D, -1), 0x501)
        args = struct.pack("<IIi", 0x9102, 0x813C, 1)
        self.probe(108, args, 0x502)
        for opts in (dict(count=2), dict(actual=0), dict(query=0x500)):
            with self.assertRaises(ValueError):
                self.probe(108, args, 0x502, **opts)
        for invalid in ((0x9102, 0x813C, 0), (0xDE1, 0x813C, 1), (0xDE1, 0x2800, 0x2601)):
            with self.assertRaisesRegex(ValueError, "invalid glTexParameter"):
                self.probe(108, struct.pack("<IIi", *invalid), 0x502)

    def test_failed_storage_preserves_levels_and_validates_binding(self):
        levels = self.ctx.levels_2d = {7: {0: (16, 16)}}
        self.ctx.binding = Mock(return_value=7)
        args = struct.pack("<IiIii", 0xDE1, 1, 0x8058, 4, 4)
        self.driver.glGetTexParameteriv.side_effect = (
            lambda target, pname, out: setattr(out._obj, "value", immutable))
        immutable = 0
        with self.assertRaisesRegex(ValueError, "expected immutable"):
            self.probe(0x21E, args, 0x502)
        self.driver.glTexStorage2D.assert_not_called()
        immutable = 1
        self.probe(0x21E, args, 0x502)
        self.ctx.binding.return_value = 0
        self.probe(0x21E, args, 0x502)
        self.assertEqual(self.driver.glGetTexParameteriv.call_count, 2)
        for target, depth, error in ((0x9009, 6, 0x502), (0x806F, 0, 0x501), (0xDE1, 1, 0x500)):
            self.probe(0x21F, struct.pack("<IiIiii", target, 3, 0x8058, 2, 2, depth), error)
        self.assertEqual(levels, {7: {0: (16, 16)}})
        for width, error in ((8193, 0x502), (0, 0x500)):
            with self.assertRaises(ValueError):
                self.probe(0x21E, struct.pack("<IiIii", 0xDE1, 1, 0x8058, width, 16), error)
        self.assertEqual(self.driver.glTexStorage2D.call_count, 2)

    def test_immutable_query_requires_one_matching_live_value(self):
        self.driver.glGetTexParameteriv.side_effect = (
            lambda target, pname, out: setattr(out._obj, "value", 1))
        for count, value in ((1, 1), (1, 0), (2, 1)):
            s = self.player.s = Stream.__new__(Stream)
            s.pos = 0
            s.data = struct.pack("<IIQQQI", 0xDE1, 0x912F, 1, 0, count, value)
            if count == value == 1:
                self.player.gl(0x49)
                self.assertEqual(s.pos, len(s.data))
            else:
                with self.assertRaises(ValueError):
                    self.player.gl(0x49)

    def test_active_texture_checks_unit_limit(self):
        for unit in (0xFFFFFFFF, 0x84C0 + 32):
            self.probe(0, struct.pack("<I", unit), 0x500)
            self.driver.glActiveTexture.assert_called_with(unit)
        with self.assertRaisesRegex(ValueError, "invalid glActiveTexture"):
            self.probe(0, struct.pack("<I", 0x84C0 + 31), 0x500)
        self.assertEqual(self.driver.glActiveTexture.call_count, 2)

    def test_bind_checks_name_and_driver(self):
        for target, error in ((0, 0x500), (0x8D40, 0x500), (0x8513, 0x502), (0x9009, 0x502)):
            self.probe(6, struct.pack("<II", target, 7), error)
            self.driver.glBindTexture.assert_called_with(target, 91)
        with self.assertRaisesRegex(ValueError, "invalid glBindTexture"):
            self.probe(6, struct.pack("<II", 0x8513, 8), 0x502)
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.probe(6, struct.pack("<II", 0x8513, 7), 0x502, actual=0)
        self.driver.glGenTextures.assert_not_called()

    def test_failed_name_calls_have_no_payload(self):
        for op, call in ((52, self.driver.glGenTextures), (33, self.driver.glDeleteTextures)):
            self.probe(op, struct.pack("<iQ", -1, 0), 0x501)
            call.assert_called_once_with(-1, None)
            with self.assertRaisesRegex(ValueError, "buffer count"):
                self.probe(op, struct.pack("<iQ", -1, 1), 0x501)

    def test_pixel_store_failures_keep_unpack_state(self):
        for key, value, error in ((0, 1, 0x500), (0xCF5, 16, 0x501), (0x806D, -1, 0x501),
                                  (0xCF2, -1, 0x501), (0xD05, 0, 0x501)):
            self.probe(90, struct.pack("<Ii", key, value), error)
            self.driver.glPixelStorei.assert_called_with(key, value)
        for key, value in ((0xCF5, 4), (0xCF2, 0), (0xDE1, -1)):
            with self.assertRaisesRegex(ValueError, "invalid glPixelStorei"):
                self.probe(90, struct.pack("<Ii", key, value), 0x501)
        self.assertEqual((self.ctx.unpack_alignment, self.ctx.unpack_offsets), (4, {0xCF2}))

    def test_mipmap_checks_target_and_recorded_query(self):
        args = struct.pack("<I", 0xDE1)
        self.probe(0x35, args, 0x502)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.probe(0x35, args, 0x502, query=0)
        with self.assertRaisesRegex(ValueError, "invalid glGenerateMipmap"):
            self.probe(0x35, args, 0x500)
        with self.assertRaisesRegex(ValueError, "invalid glGenerateMipmap"):
            self.probe(0x35, args, 0x502, count=2)
        self.driver.glGenerateMipmap.assert_called_once_with(0xDE1)

    def test_encode_mipmap_requires_immediate_error(self):
        config = struct.pack("<9I", 0x101, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(268, b"\0")
        probe = struct.pack("<II", 0x10D, 0x8513)
        frame = struct.pack("<7I", 15, 0x4000, 0x100, 16, 16, 3, 1)
        pair = probe + struct.pack("<II", 0x10A, 0x502)
        calls, _, _ = encode(config + pair + frame, 1)
        self.assertIn(struct.pack("<IIQIIQI", 0x02000035, 0x8513, 1, 0x502, 0x0200003C, 0, 0x502), calls)
        with self.assertRaisesRegex(ValueError, "observed 0"):
            encode(pair, 1)
        for tail in (b"", frame, struct.pack("<II", 0x10A, 0x501)):
            with self.assertRaisesRegex(ValueError, "mipmap"):
                encode(probe + tail, 1)
