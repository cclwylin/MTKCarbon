"""GLES uniform writes must follow the explicit, bound or active pipeline program."""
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

    def dispatch(self, op, packet):
        ctx = self.player.ctx
        bound = ctx.bound_program
        ctx.fn.reset_mock()
        tail = struct.pack("<IQI", 0x0200003C, 0, 0)
        with patch("gles_play._read", return_value=([packet + tail], {})):
            self.player.s = Stream("in-memory")
        self.player.gl(op)
        self.assertEqual(self.player.s.take(len(tail)), tail)
        self.assertEqual(ctx.bound_program, bound)
        return ctx.fn

    def replay(self, op, payload):
        return self.dispatch(op, struct.pack("<II", 1, 3) + payload)

    def test_current_program_and_pipeline_writes_use_separate_live_locations(self):
        c = self.player.ctx
        c.bound_pipeline, c.active_programs = 8, {8: 1}
        self.dispatch(0x6F, struct.pack("<IfQ", 3, -0.0, 0))
        c.bound_program = 0
        self.dispatch(0x71, struct.pack("<IiQ", 3, -31, 0))
        self.assertEqual(c.uniform_writes, {
            32: {9: ("f", struct.pack("<f", -0.0))},
            31: {7: ("i", struct.pack("<i", -31))},
        })

    def test_current_vectors_and_partial_bulk_replacement(self):
        for op, width, kind, fmt, first in (
            (0x73, 2, "f", "f", -1.5), (0x79, 3, "i", "i", -23),
            (0xDF, 1, "ui", "I", 0x80000000), (0xE1, 2, "ui", "I", 0x80000001),
            (0xE3, 3, "ui", "I", 0x80000002), (0xE5, 4, "ui", "I", 0x80000003),
        ):
            with self.subTest(op=op):
                values = [first + i for i in range(width)]
                raw = struct.pack("<" + fmt * width, *values)
                second = struct.pack("<" + fmt * width, *(v + 8 for v in values))
                data = bytes(len(raw)) + second
                header = struct.pack("<IIQQ", 3, 2, 1, 2 * width)
                fn = self.dispatch(op + 1, header + data + bytes(8))
                fn.assert_called_once_with(f"glUniform{width}{kind}v", "iip")
                writes = self.player.ctx.uniform_writes[32]
                self.assertEqual(writes, {9: (kind, bytes(len(raw))), 10: (kind, second)})
                fn = self.dispatch(op, struct.pack("<I", 3) + raw + bytes(8))
                fn.assert_called_once_with(f"glUniform{width}{kind}", "i" + ("u" if fmt == "I" else fmt) * width)
                fn.return_value.assert_called_once_with(9, *values)
                self.assertEqual(writes, {9: (kind, raw), 10: (kind, second)})

    def test_current_matrices_preserve_column_major_elements(self):
        data = struct.pack("<12f", *range(12))
        fn = self.dispatch(0xE8, struct.pack("<IIIQQ", 3, 2, 0, 1, 12) + data + bytes(8))
        fn.assert_called_once_with("glUniformMatrix2x3fv", "iibp")
        self.assertEqual(fn.return_value.call_args.args[:3], (9, 2, 0))
        self.assertEqual(self.player.ctx.uniform_writes[32], {9: ("f", data[:24]), 10: ("f", data[24:])})
        header = struct.pack("<IIIQQ", 3, 2, 1, 1, 12)
        fn = self.dispatch(0xE8, header + data + bytes(8))
        self.assertEqual(fn.return_value.call_args.args[:3], (9, 2, 1))
        self.assertEqual(ctypes.string_at(fn.return_value.call_args.args[-1], 48), data)
        self.assertEqual(self.player.ctx.uniform_writes[32], {
            9: ("f", struct.pack("<6f", 0, 2, 4, 1, 3, 5)),
            10: ("f", struct.pack("<6f", 6, 8, 10, 7, 9, 11)),
        })
        with self.assertRaisesRegex(ValueError, "transpose"):
            self.dispatch(0xE8, struct.pack("<IIIQ", 3, 2, 2, 1))

    def test_ignored_and_failed_current_uniform_writes_are_not_remembered(self):
        c = self.player.ctx
        c.fn.return_value.return_value = 25
        self.dispatch(0x4A, struct.pack("<IQQ4sQi", 2, 1, 1, b"v", 0, -1))
        self.assertNotIn((2, 0xFFFFFFFF), c.uniform_locations)
        fn = self.dispatch(0x71, struct.pack("<iiQ", -1, 42, 0))
        fn.return_value.assert_called_once_with(-1, 42)
        for op, packet in (
            (0x71, struct.pack("<Ii", 3, 42)),
            (0x72, struct.pack("<IIQQi", 3, 1, 1, 1, 42)),
            (0x7F, struct.pack("<IIIQQ", 3, 1, 0, 1, 4) + bytes(16)),
        ):
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.dispatch(op, packet + struct.pack("<QI", 1, 0x502))
            c.fn.assert_not_called()
        self.assertEqual(c.uniform_writes, {})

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

    def test_large_uniform_block_fields_keep_the_next_section_aligned(self):
        def block(tag, fields):
            return struct.pack("<IQQ8sIIIQ", tag, 1, 6, b"BlockD", 0, 4224, 1, fields)

        stream = self.player.s = Stream.__new__(Stream)
        attr = struct.pack("<IQQ4sIII", 0x44F, 1, 3, b"pos", 0x8B51, 1, 2)
        for count in (128, 168, 256):
            stream.pos = 0
            stream.data = block(0x450, count) + bytes(20 * count) + attr + struct.pack("<II", 0, 0x0200003C)
            self.assertEqual(self.player.link_interface(), [(2, b"pos")])
            self.assertEqual(stream.get(), 0x0200003C)
        for tag, count in ((0x450, 257), (0x451, 129)):
            stream.pos, stream.data = 0, block(tag, count)
            with self.assertRaisesRegex(ValueError, "too many fields"):
                self.player.link_interface()
        stream.pos, stream.data = 0, block(0x450, 168) + bytes(20 * 168 - 1)
        with self.assertRaisesRegex(ValueError, "truncated GLES packet"):
            self.player.link_interface()

    def test_initial_array_requires_link_slots_and_exact_zero_queries(self):
        c = self.player.ctx
        kind = 0x8B50  # GL_FLOAT_VEC2
        second = bytearray(8)

        def metadata(program, count, index, pname, result):
            result._obj.value = {0x8A38: 2, 0x8A37: kind}[pname]

        calls = {
            "glLinkProgram": Mock(),
            "glGetProgramiv": lambda p, pname, result: setattr(result._obj, "value", 1),
            "glGetUniformLocation": lambda p, n: 7,
            "glGetUniformIndices": lambda p, n, names, index: setattr(index._obj, "value", 0),
            "glGetActiveUniformsiv": metadata,
            "glGetUniformfv": lambda p, loc, out: ctypes.memmove(out, bytes(second), 8),
        }
        c.fn.side_effect = lambda name, *_: calls[name]
        link = struct.pack("<IQIIIQQ4sIQIII", 1, 0, 2, 0x44C, 0x44E, 1, 1, b"u", kind, 2, 3, 4, 0)
        self.dispatch(0x59, link)
        c.uniform_locations.update({(1, 3): 7, (1, 4): 8})
        c.uniform_names.update({(1, 3): b"u[0]", (1, 4): b"u[1]"})
        missing = struct.pack("<IIQQQ", 1, 4, 1, 0, 0)
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.dispatch(0x4B, missing)
        self.replay(0x4B, struct.pack("<QQQff", 1, 0, 2, 0, 0))
        self.dispatch(0x4B, missing)
        second[7] = 128  # Negative zero differs at the last bit.
        with self.assertRaisesRegex(ValueError, "uniform result differs"):
            self.dispatch(0x4B, missing)
        second[7] = 0
        for meta in ((0x8B51, 3, 4), (kind, 2, 4), (kind, 3, 5), (kind, 3, 4, 5)):
            c.uniform_arrays[1][b"u"] = meta[0], struct.pack("<" + "I" * (len(meta) - 1), *meta[1:])
            with self.assertRaisesRegex(ValueError, "link metadata"):
                self.dispatch(0x4B, missing)
        self.player.reset_uniforms(1, 31)
        self.assertFalse(c.uniform_arrays)
        self.assertFalse(c.array_bindings)

    def test_sampler_zero_binding_and_implicit_zero_have_different_second_units(self):
        c = self.player.ctx
        c.objects[5] = 35
        units = {7: 0}

        def metadata(program, count, index, pname, result):
            result._obj.value = {0x8A38: 2, 0x8A37: 0x8B5E}[pname]

        calls = {
            "glAttachShader": Mock(), "glShaderSource": Mock(), "glLinkProgram": Mock(),
            "glGetProgramiv": lambda p, pname, result: setattr(result._obj, "value", 1),
            "glGetUniformLocation": lambda p, n: 7,
            "glGetUniformIndices": lambda p, n, names, index: setattr(index._obj, "value", 0),
            "glGetActiveUniformsiv": metadata,
            "glGetUniformiv": lambda p, loc, out: out.__setitem__(0, units[loc]),
        }
        c.fn.side_effect = lambda name, *_: calls[name]
        self.dispatch(1, struct.pack("<IIQ", 1, 5, 0))
        for unit, prefix in ((0, b""), (1, b"layout(binding=0) ")):
            src = prefix + b"uniform sampler2D t[2];"
            packet = struct.pack("<IIQQQQ", 5, 1, 1, 1, 1, len(src))
            self.dispatch(98, packet + src + bytes(-len(src) % 4 + 16))
            self.dispatch(89, struct.pack("<IQIIIQQ4sIQIII", 1, 0, 2, 0x44C, 0x44E, 1, 1,
                                          b"t", 0x8B5E, 2, 3, 4, 0))
            c.uniform_locations.update({(1, 3): 7, (1, 4): 8})
            c.uniform_names.update({(1, 3): b"t[0]", (1, 4): b"t[1]"})
            self.replay(0x4C, struct.pack("<QQQi", 1, 0, 1, 0))
            units[8] = unit
            packet = struct.pack("<IIQQQ", 1, 4, 1, 0, 0)
            self.dispatch(0x4C, packet)
            units[8] = 1 - unit
            with self.assertRaisesRegex(ValueError, "uniform result differs"):
                self.dispatch(0x4C, packet)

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
