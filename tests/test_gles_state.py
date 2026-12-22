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
            textures={5: 82},
            color_mask=b"\1" * 4,
            indexed_color_masks={},
            samplers={6: 99},
            bindings={0x8892: 5},
            feedback_slots={(3, 1): (5, 50)},
            binding={0x8E25: 3, 0x8C8B: 4, 0x8A2F: 8}.__getitem__,
        )

    def query(self, op, first, second, recorded, live, count=1, token=9, errors=0):
        data = struct.pack("<IIQQQ", first, second, token, errors, count)
        data += recorded + bytes(-len(recorded) % 4) + struct.pack("<I", 0x0200003C)
        with patch("gles_play._read", return_value=([data], {})):
            self.p.s = Stream("mock")

        def write(target, pname, ptr):
            self.assertEqual(C.sizeof(ptr._obj), len(live))
            C.memmove(ptr, live, len(live))

        self.call = Mock(side_effect=write)
        self.ctx.fn = Mock(return_value=self.call)
        self.p.gl(op)
        self.assertEqual(self.p.s.get(), 0x0200003C)

    def test_indexed_blend_equation_query_width_and_slot(self):
        self.ctx.binding = {0x8824: 4}.__getitem__
        for op, fmt, name in ((0x102, "B", "glGetBooleani_v"), (0xB9, "i", "glGetIntegeri_v"),
                              (0xB7, "q", "glGetInteger64i_v")):
            expected = struct.pack("<" + fmt, 1 if op == 0x102 else 0x9294)
            for param in (0x8009, 0x883D, 0x80C8, 0x80C9, 0x80CA, 0x80CB):
                self.query(op, param, 2, expected, expected)
                self.ctx.fn.assert_called_once_with(name, "uup")
                with self.assertRaisesRegex(ValueError, "differs"):
                    self.query(op, param, 2, expected, bytes(len(expected)))
                with self.assertRaisesRegex(ValueError, "draw buffer slot"):
                    self.query(op, param, 4, expected, expected)
                self.ctx.fn.assert_not_called()

    def test_color_mask_query_reconstructs_four_components(self):
        self.ctx.binding = {0x8824: 4}.__getitem__

        def set_mask(op, data):
            with patch("gles_play._read", return_value=([data + bytes(8)], {})):
                self.p.s = Stream("mock")
            self.ctx.fn = Mock()
            self.p.gl(op)

        self.query(0x102, 0x0C23, 1, b"\1", b"\1" * 4)
        set_mask(0x308, struct.pack("<I4B", 1, 0, 1, 1, 0))
        for op, fmt in ((0x102, "B"), (0xB9, "i"), (0xB7, "q")):
            # The wire carries only red. Never pass a scalar pointer to GL.
            red = struct.pack("<" + fmt, 0)
            live = struct.pack("<4" + fmt, 0, 1, 1, 0)
            self.query(op, 0x0C23, 1, red, live)
            with self.assertRaisesRegex(ValueError, "differs"):
                self.query(op, 0x0C23, 1, red, struct.pack("<4" + fmt, 0, 1, 1, 1))
        self.query(0x102, 0x0C23, 0, b"\1", b"\1" * 4)
        with self.assertRaisesRegex(ValueError, "recorded color mask"):
            self.query(0x102, 0x0C23, 1, b"\1", b"\1" * 4)
        self.ctx.fn.assert_not_called()
        set_mask(19, b"\1\0\1\0")
        self.query(0x102, 0x0C23, 1, b"\1", b"\1\0\1\0")
        with self.assertRaisesRegex(ValueError, "draw buffer slot"):
            set_mask(0x13F, struct.pack("<I4B", 4, 0, 0, 0, 0))
        self.ctx.fn.assert_not_called()

    def test_indexed_limits_and_result_width(self):
        for limit, pnames in (
            (0x8E59, (0x8E52,)),
            (0x92DC, (0x92C2, 0x92C3)),
            (0x90DD, (0x90D4, 0x90D5)),
            (0x8F38, (0x8F3B, 0x8F3C, 0x8F3D, 0x8F3E, 0x906E)),
            (None, (0x91BE, 0x91BF)),
        ):
            self.ctx.binding = {limit: 2}.__getitem__
            size = 3 if limit is None else 2
            for pname in pnames:
                for op, value in ((0x102, b"\1"), (0xB9, bytes(4)), (0xB7, struct.pack("<q", 2**34))):
                    self.query(op, pname, size - 1, value, value)
                    with self.assertRaisesRegex(ValueError, "out of range"):
                        self.query(op, pname, size, value, value)
                    self.ctx.fn.assert_not_called()
        with self.assertRaisesRegex(ValueError, "unsupported indexed boolean"):
            self.query(0x102, 0x8E51, 0, b"\1", b"\1")
        self.ctx.fn.assert_not_called()

    def test_indexed_buffer_and_image_names(self):
        for pname, limit, live in ((0x92C1, 0x92DC, 71), (0x90D3, 0x90DD, 71), (0x8F3A, 0x8F38, 82)):
            self.ctx.binding = {limit: 2}.__getitem__
            self.query(0x102, pname, 1, b"\1", b"\1")
            for op, width in ((0xB9, 4), (0xB7, 8)):
                self.query(op, pname, 1, bytes(width), bytes(width))
                key = (5).to_bytes(width, "little")
                self.query(op, pname, 1, key, live.to_bytes(width, "little"))
                with self.assertRaisesRegex(ValueError, "differs"):
                    self.query(op, pname, 1, key, key)
                with self.assertRaisesRegex(ValueError, "unknown indexed"):
                    self.query(op, pname, 1, (9).to_bytes(width, "little"), bytes(width))
                self.ctx.fn.assert_not_called()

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

    def test_framebuffer_layers_and_sample_counts(self):
        def call(op, *words):
            payload = struct.pack("<" + "I" * len(words) + "I", *words, 0x0200003C)
            with patch("gles_play._read", return_value=([payload], {})):
                self.p.s = Stream("mock")
            self.p.gl(op)
            self.assertEqual(self.p.s.get(), 0x0200003C)

        def query(*args):
            C.cast(args[-1], C.POINTER(C.c_int))[0] = live

        attach = Mock()
        default = Mock()
        self.ctx.textures = {1: 52}
        self.ctx.attach_2d = Mock()
        self.ctx.levels_2d = {}
        calls = {"glFramebufferTexture": attach, "glFramebufferParameteri": default,
                 "glGetError": lambda: 0, "glGetFramebufferParameteriv": query,
                 "glGetFramebufferAttachmentParameteriv": query,
                 "glGetTexLevelParameteriv": query, "glGetRenderbufferParameteriv": query}
        self.ctx.fn = lambda name, *_: calls[name]
        call(0x1AF, 0x8CA9, 0x8CE0, 1, 0, 0, 0)
        attach.assert_called_once_with(0x8CA9, 0x8CE0, 52, 0)
        self.ctx.attach_2d.assert_called_once_with(0x8CA9, 0x8CE0, 0)
        with self.assertRaises(ValueError):
            call(0x1AF, 0x8CA9, 0x8CE0, 9, 0, 0, 0)
        call(0x100, 0x8CA9, 0x9312, 12, 0, 0)
        default.assert_called_once_with(0x8CA9, 0x9312, 12)
        for pname, value in ((0x9310, 16384), (0x9311, 257), (0x9313, 3), (0x9310, 0)):
            call(0x100, 0x8CA9, pname, value, 0, 0)
            default.assert_called_with(0x8CA9, pname, value)
        default.reset_mock()
        for pname, value, errors in ((0x9315, 1, 0), (0x9313, 0xFFFFFFFF, 0), (0x9310, 0, 1)):
            with self.assertRaisesRegex(ValueError, "invalid framebuffer default"):
                call(0x100, 0x8CA9, pname, value, errors, 0)
        default.assert_not_called()
        for op, args, live in ((0x103, (0x8CA9, 0x9312), 12),
                               (0x42, (0x8D41, 0x8CAB), 4),
                               (0x10D, (0x9100, 0, 0x9106), 4),
                               (0x3E, (0x8CA9, 0x8CE0, 0x8DA7), 1)):
            call(op, *args, 1, 0, 0, 0, 1, 0, live)
            with self.assertRaises(ValueError):
                call(op, *args, 1, 0, 0, 0, 1, 0, live + 1)
            with self.assertRaises(ValueError):
                call(op, *args, 1, 0, 0, 0, 2, 0, live, live)

    def test_multisample_texture_storage(self):
        for op, target, layers in ((0x133, 0x9100, ()), (0x165, 0x9102, (32,)),
                                   (0x325, 0x9102, (32,))):
            for samples, size, fixed, errors in (
                (2, 128, 0, 0), (4, 32, 1, 0), (0, 128, 1, 0), (1, 128, 2, 0),
                (64, 8192, 1, 0), (2, 32, 0, 1)
            ):
                args = (target, samples, 0x8058, size, size, *layers, fixed)
                data = struct.pack("<" + "I" * len(args) + "QI", *args, errors, 0x0200003C)
                with patch("gles_play._read", return_value=([data], {})):
                    self.p.s = Stream("mock")
                self.ctx.fn = Mock()
                if not samples or fixed > 1 or size == 8192 or errors:
                    with self.assertRaises(ValueError):
                        self.p.gl(op)
                    self.ctx.fn.assert_not_called()
                else:
                    self.p.gl(op)
                    if layers:
                        self.ctx.fn.assert_called_once_with("glTexStorage3DMultisample", "uiuiiib")
                    else:
                        self.ctx.fn.assert_called_once_with("glTexStorage2DMultisample", "uiuiib")
                    self.ctx.fn.return_value.assert_called_once_with(*args)
                    self.assertEqual(self.p.s.get(), 0x0200003C)

    def test_multisample_texture_sample_count_errors(self):
        def replay(samples, recorded, queried, live, *, limit=8, errors=1):
            args = (0x9100, samples, 0x8058, 64, 64, 0)
            data = struct.pack("<6IQIIQI", *args, errors, recorded, 0x0200003C, 0, queried)
            with patch("gles_play._read", return_value=([data], {})):
                self.p.s = Stream("mock")

            def query(target, internal, pname, size, ptr):
                self.assertEqual((target, internal, pname, size), (0x9100, 0x8058, 0x80A9, 1))
                ptr._obj.value = limit

            self.storage = Mock()
            calls = {"glGetInternalformativ": query, "glTexStorage2DMultisample": self.storage,
                     "glGetError": Mock(return_value=live)}
            self.ctx.fn = lambda name, *rest: calls[name]
            self.p.gl(0x133)
            self.storage.assert_called_once_with(*args)
            self.assertEqual(self.p.s.get("IQI"), (0x0200003C, 0, queried))

        for samples, error in ((9, 0x502), (0, 0x501)):
            replay(samples, error, error, error)
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                replay(samples, error, error, 0)
            for recorded, queried in ((error, 0), (0, error)):
                with self.assertRaises(ValueError):
                    replay(samples, recorded, queried, error)
                self.storage.assert_not_called()
        for samples, limit, count in ((8, 8, 1), (9, 0, 1), (65, 8, 1), (9, 8, 2)):
            with self.assertRaises(ValueError):
                replay(samples, 0x502, 0x502, 0x502, limit=limit, errors=count)
            self.storage.assert_not_called()
