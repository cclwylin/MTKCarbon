"""Indexed draw ranges and empty draws between primitive restart markers."""
import ctypes
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream
from gles_record import encode


def words(*values):
    return struct.pack("<" + "I" * len(values), *values)


def blob(data):
    return struct.pack("<Q", len(data)) + data + bytes(-len(data) % 4)


def packet(op, kind=0x1401, count=0, indices=b"", bounds=(0, 209), table=bytes(8),
           *, instances=1, base=0):
    fields = words(5, *bounds) if op in (0xA7, 0x30B) else words(5)
    fields += struct.pack("<IIQ", count, kind, 0x10000) + blob(indices)
    if op in (0xA6, 0x146, 0x30A):
        fields += words(instances)
    if op in (0x146, 0x309, 0x30A, 0x30B):
        fields += struct.pack("<i", base)
    return fields + table + bytes(8)


class RangeTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.ctx = self.player.ctx = SimpleNamespace(
            enabled=set(), arrays={}, bindings={}, divisors={}, restart=True, vao=0,
            fn=Mock(return_value=Mock()),
        )

    def read(self, op, data):
        with patch("gles_play._read", return_value=([data + words(0x0200003C)], {})):
            self.player.s = Stream("test")
        self.player.draw(op)
        self.assertEqual(self.player.s.get(), 0x0200003C)

    def test_live_split_binding_bounds_include_both_offsets(self):
        c = self.ctx
        c.vao, c.split_vaos = 9, {9}
        c.enabled, c.buffers, c.check = {2}, {1: 91}, Mock()
        c.arrays[2] = (4, 0x1406, False, 64, 77, 1000)  # stale legacy pointer
        attrib = {0x82D4: 3, 0x82D5: 8, 0x8623: 4, 0x8625: 0x1406, 0x889F: 91}
        binding = {0x82D7: 4, 0x82D8: 0, 0x82D6: 0}
        draw = Mock()

        def attribute(index, pname, out):
            self.assertEqual(index, 2)
            out._obj.value = attrib[pname]

        def indexed(pname, slot, out):
            self.assertEqual(slot, 3)
            out._obj.value = binding[pname]

        calls = {"glGetVertexAttribiv": attribute, "glGetIntegeri_v": indexed,
                 "glGetInteger64i_v": indexed, "glDrawArraysInstanced": draw}
        c.fn = lambda name, *_: calls[name]
        for stride, divisor, size in ((0, 0, 28), (16, 2, 44), (16, 0, 172)):
            binding[0x82D8], binding[0x82D6] = stride, divisor
            c.buffer_sizes = {1: size}
            data = words(5, 0, 10, 4, 0, 0, 0, 0)
            self.read(0xA4, data)
            c.buffer_sizes[1] -= 1
            with self.assertRaisesRegex(ValueError, "buffer bounds"):
                self.read(0xA4, data)
        self.assertEqual(draw.call_count, 3)

    def test_range_honors_restart_for_all_index_widths(self):
        for kind, fmt in ((0x1401, "B"), (0x1403, "H"), (0x1405, "I")):
            with self.subTest(kind=kind):
                marker = (1 << (8 * struct.calcsize(fmt))) - 1
                raw = struct.pack("<5" + fmt, marker, 2, 3, 4, marker)
                data = packet(0xA7, kind, 5, raw, (2, 4))
                self.ctx.restart = True
                self.read(0xA7, data)
                self.ctx.fn.assert_called_with("glDrawRangeElements", "uuuiup")
                args = self.ctx.fn.return_value.call_args.args
                self.assertEqual(args[:5], (5, 2, 4, 5, kind))
                self.assertEqual(ctypes.string_at(args[-1], len(raw)), raw)
                self.ctx.restart = False
                with self.assertRaisesRegex(ValueError, "outside declared"):
                    self.read(0xA7, data)

    def test_base_vertex_client_indices_preserve_signed_base_and_instance_order(self):
        raw = struct.pack("<4H", 2, 3, 4, 0xFFFF)
        for ops, name, fmt, prefix, suffix in (
            ((0x145, 0x1A8, 0x309), "glDrawElementsBaseVertex", "uiupi", (5, 4, 0x1403), (-2,)),
            ((0x146, 0x1A9, 0x30A), "glDrawElementsInstancedBaseVertex", "uiupii", (5, 4, 0x1403), (7, -2)),
            ((0x147, 0x1AA, 0x30B), "glDrawRangeElementsBaseVertex", "uuuiupi", (5, 2, 4, 4, 0x1403), (-2,)),
        ):
            data = packet(ops[-1], 0x1403, 4, raw, (2, 4), instances=7, base=-2)
            for op, ext in zip(ops, ("", "EXT", "OES"), strict=True):
                with self.subTest(op=op):
                    self.read(op, data)
                    self.ctx.fn.assert_called_with(name + ext, fmt)
                    args = self.ctx.fn.return_value.call_args.args
                    self.assertEqual(args[:len(prefix)], prefix)
                    self.assertEqual(ctypes.string_at(args[len(prefix)], len(raw)), raw)
                    self.assertEqual(args[len(prefix) + 1:], suffix)

    def test_base_vertex_range_checks_raw_indices_then_adjusted_buffer_bounds(self):
        c = self.ctx
        c.bindings, c.buffer_data, c.index_bounds = {0x8893: 9}, {9: bytes([2, 3, 4])}, {}
        c.enabled, c.arrays, c.buffer_sizes = {0}, {0: (2, 0x1406, 0, 0, 7, 0)}, {7: 24}

        def draw(lo, hi, base):
            self.read(0x30B, struct.pack("<5IQiQQ", 5, lo, hi, 3, 0x1401, 0, base, 0, 0))

        draw(2, 4, -2)
        c.fn.return_value.assert_called_once_with(5, 2, 4, 3, 0x1401, 0, -2)
        with self.assertRaisesRegex(ValueError, "outside declared"):
            draw(0, 2, -2)
        with self.assertRaisesRegex(ValueError, "index bounds"):
            draw(2, 4, -3)
        with self.assertRaisesRegex(ValueError, "buffer bounds"):
            draw(2, 4, -1)
        self.assertEqual(c.fn.return_value.call_count, 1)

    def test_invalid_pipeline_draw_requires_both_status_and_error(self):
        c = self.ctx
        c.bound_program, c.bound_pipeline, c.pipelines = 0, 7, {7: 87}
        c.check = Mock()
        draw = Mock()
        calls = {"glDrawArrays": draw, "glGetError": lambda: actual,
                 "glGetProgramPipelineiv": lambda pipe, pname, out: setattr(out._obj, "value", status)}
        c.fn = lambda name, *_: calls[name]
        for status, actual in ((0, 0x502), (1, 0x502), (0, 0)):
            data = words(4, 0, 3, 0, 0, 1, 0, 0x502)
            if status or not actual:
                with self.assertRaises(ValueError):
                    self.read(40, data)
            else:
                self.read(40, data)
        self.assertEqual(draw.call_count, 2)

    def test_tessellation_draw_requires_matching_stages_and_live_error(self):
        c = self.ctx
        c.bound_program, c.objects, c.check = 5, {5: 11}, Mock()
        c.binding = {0x8B8D: 11}.__getitem__
        draw = Mock()
        error = Mock(return_value=0x502)

        def query(program, pname, out):
            self.assertEqual(program, 11)
            out._obj.value = {0x8B82: linked, 0x8258: separable}[pname]

        def shader_type(shader, pname, out):
            self.assertEqual(pname, 0x8B4F)
            out._obj.value = stages[shader]

        calls = {"glDrawArrays": draw, "glGetError": error,
                 "glGetProgramiv": query, "glGetShaderiv": shader_type}
        c.fn = lambda name, *_: calls[name]

        def packet(mode, returned=0x502):
            return words(mode, 0, 3, 0, 0, 1, 0, 0x502, 0x0200003C, 0, 0, returned)

        linked = 1
        for tess in ((), (0x8E87,), (0x8E88,), (0x8E87, 0x8E88)):
            separable = int(len(tess) == 1)
            stages = dict(enumerate((0x8B31, 0x8B30, *tess), 1))
            c.program_shaders = {11: set(stages)}
            mode = 4 if len(tess) == 2 else 14
            draw.reset_mock()
            self.read(40, packet(mode))
            draw.assert_called_once_with(mode, 0, 3)
            draw.reset_mock()
            with self.assertRaisesRegex(ValueError, "glGetError"):
                self.read(40, packet(mode, 0))
            separable ^= 1
            with self.assertRaisesRegex(ValueError, "separability"):
                self.read(40, packet(mode))
            draw.assert_not_called()
        with self.assertRaisesRegex(ValueError, "primitive mismatch"):
            self.read(40, packet(14))
        separable, linked = 0, 0
        with self.assertRaisesRegex(ValueError, "link"):
            self.read(40, packet(4))
        draw.assert_not_called()
        linked, error.return_value = 1, 0
        with self.assertRaisesRegex(ValueError, "draw error mismatch"):
            self.read(40, packet(4))
        draw.assert_called_once_with(4, 0, 3)

    def test_geometry_draw_requires_incompatible_live_primitive_and_matching_error(self):
        c = self.ctx
        c.bound_program, c.objects, c.check = 3, {3: 71}, Mock()
        draw = Mock()

        def query(program, pname, out):
            self.assertEqual((program, pname), (71, 0x8917))
            out._obj.value = primitive

        error = Mock(return_value=0x502)
        calls = {"glDrawArrays": draw, "glGetError": error, "glGetProgramiv": query}
        c.fn = lambda name, *_: calls[name]

        def packet(mode, count=1, recorded=0x502, returned=0x502):
            return words(mode, 0, 1, 0, 0, count, 0, recorded, 0x0200003C, 0, 0, returned)

        for primitive, compatible in ((0, (0,)), (1, (1, 2, 3)), (4, (4, 5, 6)),
                                      (10, (10, 11)), (12, (12, 13))):
            for mode in (*range(7), *range(10, 14)):
                with self.subTest(primitive=primitive, mode=mode):
                    draw.reset_mock()
                    if mode in compatible:
                        with self.assertRaisesRegex(ValueError, "primitive mismatch"):
                            self.read(40, packet(mode))
                        draw.assert_not_called()
                    else:
                        self.read(40, packet(mode))
                        draw.assert_called_once_with(mode, 0, 1)

        primitive = 0
        draw.reset_mock()
        for data in (packet(7), packet(14), packet(1, count=2), packet(1, recorded=0x501),
                     packet(1, returned=0), packet(1)[:-16]):
            with self.assertRaises(ValueError):
                self.read(40, data)
        c.check.side_effect = ValueError("geometry query failed")
        with self.assertRaisesRegex(ValueError, "query failed"):
            self.read(40, packet(1))
        draw.assert_not_called()
        c.check.side_effect = None
        for actual in (0, 0x501):
            error.return_value = actual
            with self.assertRaisesRegex(ValueError, "draw error mismatch"):
                self.read(40, packet(1))

    def test_invalid_ranges_are_never_submitted(self):
        for bounds in [(2, 1), (0, 2), (2, 4)]:
            with self.assertRaisesRegex(ValueError, "range"):
                self.read(0xA7, packet(0xA7, count=3, indices=bytes([1, 2, 3]), bounds=bounds))
        self.ctx.fn.assert_not_called()

    def test_empty_client_table_keeps_following_packet_aligned(self):
        self.ctx.enabled = {0}
        self.ctx.arrays[0] = (2, 0x1406, 0, 0, 0, 0)
        wrapped = (1 << 64) - 8
        for op, skip, length in [(0xA7, 0, 1680), (41, wrapped, 16), (0xA6, wrapped, 16)]:
            table = struct.pack("<QIQ", 1, 0, skip) + blob(bytes(length))
            self.read(op, packet(op, table=table))
        for index, skip, length in [(1, 0, 16), (0, 1, 16), (0, wrapped, 8), (0, 0, 19)]:
            table = struct.pack("<QIQ", 1, index, skip) + blob(bytes(length))
            with self.assertRaises(ValueError):
                self.read(41, packet(41, table=table))
        self.ctx.fn.assert_not_called()

    def test_recorder_accepts_range_or_base_draw_as_only_graphics_call(self):
        config = words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        for op in (0xA7, 0x146, 0x309, 0x30A, 0x30B):
            with self.subTest(op=op):
                draw = words(0x02000000 | op) + packet(op, count=3, indices=bytes([1, 2, 3]), base=-1)
                events = words(0x101) + config + words(0x102, len(draw)) + draw
                output, size, compute = encode(events + words(0x100, 160, 90, 3, 1), 1)
                self.assertIn(draw, output)
                self.assertEqual(size, 57600)
                self.assertFalse(compute)
