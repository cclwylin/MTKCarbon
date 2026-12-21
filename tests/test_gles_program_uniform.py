"""Direct GLES uniform packets use the explicit program even when another is bound."""
import ctypes
import struct
import unittest
from unittest.mock import Mock, patch

from gles_play import Context, Player, Stream


class ProgramUniformTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        ctx = self.player.ctx = Context()
        ctx.context = 1
        ctx.bound_program = 2
        ctx.objects = {1: 31, 2: 32}
        ctx.uniform_locations = {(1, 3): 7, (2, 3): 9}
        ctx.check = Mock()
        ctx.fn = Mock()

    def replay(self, op, payload):
        ctx = self.player.ctx
        ctx.fn.reset_mock()
        tail = struct.pack("<IQI", 0x0200003C, 0, 0)
        wire = struct.pack("<II", 1, 3) + payload + tail
        with patch("gles_play._read", return_value=([wire], {})):
            self.player.s = Stream("in-memory")
        self.player.gl(op)
        self.assertEqual(self.player.s.take(len(tail)), tail)
        self.assertEqual(ctx.bound_program, 2)
        return ctx.fn

    def test_values_and_two_element_vector_arrays(self):
        for base, suffix, fmt, first in (
            (0x111, "f", "f", -1.5), (0x113, "i", "i", -23), (0x115, "ui", "I", 0x80000000),
        ):
            for width in range(1, 5):
                op = base + 6 * (width - 1)
                name = f"glProgramUniform{width}{suffix}"
                with self.subTest(name=name):
                    values = [first + i for i in range(2 * width)]
                    raw = struct.pack("<" + fmt * len(values), *values)
                    fn = self.replay(op, raw[:4 * width] + bytes(8))
                    fn.assert_called_once_with(name, "ui" + ("u" if fmt == "I" else fmt) * width)
                    fn.return_value.assert_called_once_with(31, 7, *values[:width])
                    fn = self.replay(op + 1, struct.pack("<IQQ", 2, 1, len(values)) + raw + bytes(8))
                    fn.assert_called_once_with(name + "v", "uiip")
                    args = fn.return_value.call_args.args
                    self.assertEqual(args[:-1], (31, 7, 2))
                    self.assertEqual(ctypes.string_at(args[-1], len(raw)), raw)
                    self.assertEqual(self.player.ctx.uniform_writes[31][8], (suffix, raw[4 * width:]))

    def test_matrix_dimensions_and_transpose(self):
        dims = (("2", 4), ("2x3", 6), ("2x4", 8), ("3", 9), ("3x2", 6),
                ("3x4", 12), ("4", 16), ("4x2", 8), ("4x3", 12))
        for op, (dim, size) in enumerate(dims, 0x129):
            for transpose in (0, 1):
                with self.subTest(dim=dim, transpose=transpose):
                    raw = struct.pack("<" + "f" * (2 * size), *range(2 * size))
                    header = struct.pack("<IIQQ", 2, transpose, 1, 2 * size)
                    fn = self.replay(op, header + raw + bytes(8))
                    fn.assert_called_once_with(f"glProgramUniformMatrix{dim}fv", "uiibp")
                    args = fn.return_value.call_args.args
                    self.assertEqual(args[:-1], (31, 7, 2, transpose))
                    self.assertEqual(ctypes.string_at(args[-1], len(raw)), raw)
                    # The second matrix is queried in column-major order.
                    values = range(size, 2 * size)
                    if transpose:
                        cols = int(dim[0])
                        values = [x for col in range(cols) for x in values[col::cols]]
                    expected = struct.pack("<" + "f" * size, *values)
                    self.assertEqual(self.player.ctx.uniform_writes[31][8], ("f", expected))

    def test_malformed_setters_do_not_dispatch(self):
        for op, payload in (
            (0x111, struct.pack("<fQI", 1, 1, 0x502)),
            (0x112, struct.pack("<IQQ", 2, 1, 1) + bytes(12)),
            (0x112, struct.pack("<IQQ", 1, 0, 1) + bytes(12)),
            (0x112, struct.pack("<IQQIQI", 1, 1, 1, 0, 1, 0x501)),
            (0x129, struct.pack("<IIQQ", 1, 2, 1, 4) + bytes(24)),
            (0x12A, struct.pack("<IIQQ", 1, 0, 1, 4) + bytes(24)),
        ):
            with self.subTest(op=op, payload=payload):
                with self.assertRaises(ValueError):
                    self.replay(op, payload)
                self.player.ctx.fn.return_value.assert_not_called()

    def test_uint_query_compares_all_components(self):
        raw = struct.pack("<II", 0xFFFFFFFF, 0x80000000)
        self.player.ctx.fn.return_value.side_effect = lambda p, loc, dst: ctypes.memmove(dst, raw, 8)
        header = struct.pack("<QQ", 1, 0)
        fn = self.replay(0xC5, header + struct.pack("<Q", 2) + raw)
        fn.assert_called_once_with("glGetUniformuiv", "uip")
        self.assertEqual([c.args[:2] for c in fn.return_value.call_args_list], [(31, 7)] * 2)
        for count, data in ((1, raw[:4]), (2, raw[:4] + bytes(4)), (3, raw + bytes(4))):
            with self.assertRaises(ValueError):
                self.replay(0xC5, header + struct.pack("<Q", count) + data)

    def test_omitted_array_query_needs_named_active_element_and_write(self):
        c = self.player.ctx
        c.uniform_names = {(1, 3): b"u.value[1]"}
        c.uniform_writes = {31: {7: ("f", struct.pack("<f", -4.5))}}
        uniform_type = 0x8B56  # GL_BOOL
        size = 2

        def indices(program, count, names, result):
            self.assertEqual((program, count, names[0]), (31, 1, b"u.value[0]"))
            result._obj.value = 2

        def metadata(program, count, index, pname, result):
            self.assertEqual((program, count, index._obj.value), (31, 1, 2))
            result._obj.value = {0x8A38: size, 0x8A37: uniform_type}[pname]

        calls = {
            "glGetUniformLocation": lambda p, n: 6,
            "glGetUniformIndices": indices, "glGetActiveUniformsiv": metadata,
        }
        def result(program, location, output):
            self.assertEqual((program, location), (31, 7))
            output[0] = 1.0

        calls["glGetUniformfv"] = result
        c.fn.side_effect = lambda name, *_: calls[name]
        absent = struct.pack("<QQQ", 1, 0, 0)
        self.replay(0x4B, absent)
        uniform_type = 0x1406
        with self.assertRaisesRegex(ValueError, "uniform result differs"):
            self.replay(0x4B, absent)
        size = 1
        with self.assertRaisesRegex(ValueError, "index out of range"):
            self.replay(0x4B, absent)
        c.uniform_writes.clear()
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.replay(0x4B, absent)
        self.player.reset_uniforms(1, 31)
        self.assertEqual(c.uniform_locations, {(2, 3): 9})
        self.assertEqual(c.uniform_names, {})
        with self.assertRaisesRegex(ValueError, "empty uniform result"):
            self.replay(0x4B, absent)

    def test_binding_layout_uses_verified_first_sampler_and_checks_each_unit(self):
        c = self.player.ctx
        c.uniform_names = {(1, 3): b"tex[0]"}
        kind = 0x8B5E
        units = {7: 125, 8: 126}

        def metadata(program, count, index, pname, result):
            result._obj.value = {0x8A38: 2, 0x8A37: kind}[pname]

        calls = {
            "glGetUniformLocation": lambda p, n: 7,
            "glGetUniformIndices": lambda p, n, names, index: setattr(index._obj, "value", 1),
            "glGetActiveUniformsiv": metadata,
            "glGetUniformiv": lambda p, loc, out: out.__setitem__(0, units[loc]),
        }
        c.fn.side_effect = lambda name, *_: calls[name]
        self.replay(0x4C, struct.pack("<QQQi", 1, 0, 1, 125))
        c.uniform_names[1, 3] = b"tex[1]"
        c.uniform_locations[1, 3] = 8
        absent = struct.pack("<QQQ", 1, 0, 0)
        self.replay(0x4C, absent)
        units[8] = 128
        with self.assertRaisesRegex(ValueError, "uniform result differs"):
            self.replay(0x4C, absent)
        kind = 0x1404  # An ordinary integer array has no consecutive-unit rule.
        with self.assertRaisesRegex(ValueError, "unsupported uniform binding"):
            self.replay(0x4C, absent)
        self.player.reset_uniforms(1, 31)
        self.assertEqual(c.array_bindings, {})
