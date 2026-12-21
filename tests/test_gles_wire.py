"""GLES packet and event validation without creating a GPU context."""
import ctypes
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Context, Player, Stream, attribute_bytes, pixel_pack, client_pixels
from gles_record import DISPLAY, OK, PTR, SURFACE, egl, encode, setup


def words(*values):
    return struct.pack("<" + "I" * len(values), *values)


def stream(payload, external=None):
    with patch("gles_play._read", return_value=([payload], external or {})):
        return Stream("in-memory")


class GLESWireTests(unittest.TestCase):
    def test_compressed_3d_uploads_keep_all_slices_and_next_packet(self):
        # Two 12x10 ASTC array layers, one 16-byte block apiece.
        raw = bytes(range(32))
        for op, name, fmt, args in (
            (0x9B, "glCompressedTexImage3D", "uiuiiiiip", (0x8C1A, 0, 0x93BC, 12, 10, 2, 0, 32)),
            (0x9C, "glCompressedTexSubImage3D", "uiiiiiiiuip", (0x8C1A, 0, 0, 0, 1, 12, 10, 2, 0x93BC, 32)),
        ):
            with self.subTest(op=op):
                player = Player.__new__(Player)
                player.ctx = SimpleNamespace(unpack_offsets=set(), bindings={}, fn=Mock())
                end = words(0, 0, 0x0200003C)
                player.s = stream(words(*args, PTR, 0, len(raw), 0) + raw + end)
                player.image(op)
                player.ctx.fn.assert_called_once_with(name, fmt)
                player.ctx.fn.return_value.assert_called_once_with(*args, raw)
                self.assertEqual(player.s.get(), 0x0200003C)
                player.ctx.fn.reset_mock()
                player.s = stream(words(*args, PTR, 0, 16, 0) + raw[:16] + end)
                with self.assertRaisesRegex(ValueError, "compressed texture length"):
                    player.image(op)
                player.ctx.fn.assert_not_called()

    def test_compressed_array_unpack_offsets_are_not_client_pointers(self):
        player = Player.__new__(Player)
        player.ctx = SimpleNamespace(unpack_offsets=set(), bindings={0x88EC: 3},
                                     buffer_sizes={3: 48}, fn=Mock())
        args = (0x8C1A, 0, 0x93BC, 12, 10, 2, 0, 32)
        for offset in (0, 16):
            player.s = stream(words(*args, offset, 0) + (bytes(8) if offset else b"")
                              + words(0, 0, 0x0200003C))
            player.image(0x9B)
            player.ctx.fn.return_value.assert_called_once_with(*args, offset)
            self.assertEqual(player.s.get(), 0x0200003C)
            player.ctx.fn.reset_mock()
        player.s = stream(words(*args, 17, 0, 0, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "compressed PBO range"):
            player.image(0x9B)
        player.ctx.fn.assert_not_called()

    def indirect_player(self, indexed, instances=10000, reserved=0):
        player = Player.__new__(Player)
        command = words(6, instances, 2, 0, reserved) if indexed else words(6, instances, 0, reserved)
        buffers = {0x8F3F: ctypes.create_string_buffer(command),
                   0x8893: ctypes.create_string_buffer(struct.pack("<6H", 0, 1, 2, 1, 3, 2))}
        draw = Mock()
        mapping = Mock(side_effect=lambda target, *args: ctypes.addressof(buffers[target]))
        unmap = Mock(return_value=1)
        funcs = {"glMemoryBarrier": Mock(), "glMapBufferRange": mapping, "glUnmapBuffer": unmap,
                 "glDrawArraysIndirect": draw, "glDrawElementsIndirect": draw}
        player.ctx = SimpleNamespace(
            fn=lambda name, *args: funcs[name], bindings={0x8F3F: 1, 0x8893: 2},
            buffer_sizes={1: 4 + len(command), 2: 16, 3: 160000, 4: 64 if indexed else 96},
            enabled={0, 1}, vao=0, divisors={0: 1}, restart=False,
            arrays={0: (4, 0x1406, 0, 16, 3, 0), 1: (4, 0x1406, 0, 16, 4, 0)},
            buffer_data={2: bytes(16)}, index_bounds={2: {(4, 6, 2, -1): (0, 0)}})
        player.s = stream(words(4, *([0x1403] if indexed else []), 4, 0, 0, 0, 0x0200003C))
        return player, draw, mapping, unmap, buffers

    def test_large_indirect_instance_count_uses_total_and_divisor_bounds(self):
        for indexed, op in ((False, 0xFE), (True, 0xFF)):
            with self.subTest(indexed=indexed):
                player, draw, mapping, unmap, _ = self.indirect_player(indexed)
                player.draw(op)
                mapping.assert_any_call(0x8F3F, 4, 20 if indexed else 16, 1)
                if indexed:
                    mapping.assert_called_with(0x8893, 4, 12, 1)
                    draw.assert_called_once_with(4, 0x1403, 4)
                else:
                    draw.assert_called_once_with(4, 4)
                self.assertEqual(unmap.call_count, 2 if indexed else 1)
                self.assertEqual(player.s.get(), 0x0200003C)
                for instances, reserved, reason in ((10000, 0, "vertex buffer bounds"),
                                                    (10000, 1, "indirect draw parameters"),
                                                    (2666667, 0, "draw count")):
                    player, draw, _, _, _ = self.indirect_player(indexed, instances, reserved)
                    player.ctx.buffer_sizes[3] -= 1
                    with self.assertRaisesRegex(ValueError, reason):
                        player.draw(op)
                    draw.assert_not_called()

    def test_indirect_elements_check_gpu_indices_and_map_extents(self):
        player, draw, mapping, unmap, buffers = self.indirect_player(True)
        # The GPU changed the last index after the cached host upload.
        struct.pack_into("<H", buffers[0x8893], 10, 4)
        with self.assertRaisesRegex(ValueError, "vertex buffer bounds"):
            player.draw(0xFF)
        draw.assert_not_called()
        unmap.assert_called_with(0x8893)
        for key in (1, 2):
            player, draw, mapping, _, _ = self.indirect_player(True)
            player.ctx.buffer_sizes[key] -= 1
            with self.assertRaisesRegex(ValueError, "indirect draw buffer range"):
                player.draw(0xFF)
            self.assertEqual(mapping.call_count, key - 1)
            draw.assert_not_called()

    def test_direct_compute_dispatch_limits_and_next_barrier(self):
        player = Player.__new__(Player)
        player.current = 1
        dispatch = Mock()
        player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=dispatch), check=Mock(),
                                     bound_program=0)
        for grid in ((512, 512, 1), (65535, 1, 1), (256, 256, 4)):
            player.s = stream(words(*grid, 0, 0, 0x0200010F))
            player.gl(0xFC)
            dispatch.assert_called_once_with(*grid)
            self.assertTrue(player.dispatched)
            self.assertEqual(player.s.get(), 0x0200010F)
            dispatch.reset_mock()
        for grid, error in (((513, 512, 1), 0), ((1, 65536, 1), 0),
                            ((1, 1, 0), 0), ((512, 512, 1), 1)):
            player.dispatched = False
            player.s = stream(words(*grid, error, 0))
            with self.assertRaisesRegex(ValueError, "dispatch"):
                player.gl(0xFC)
            dispatch.assert_not_called()
            self.assertFalse(player.dispatched)

    def test_large_grid_requires_single_invocation_compute_program(self):
        player = Player.__new__(Player)
        player.current = 1
        dispatch = Mock()

        def query(program, pname, result):
            self.assertEqual((program, pname), (13, 0x8267))
            result[:] = local

        player.ctx = SimpleNamespace(
            context=1, bound_program=7, objects={7: 13}, check=Mock(),
            fn=lambda name, *_: {"glGetProgramiv": query, "glDispatchCompute": dispatch}[name],
        )
        local = (1, 1, 1)
        for grid in ((1001, 1001, 1), (1201, 1201, 1), (1536, 1024, 1)):
            player.s = stream(words(*grid, 0, 0, 0x0200010F))
            player.gl(0xFC)
            dispatch.assert_called_once_with(*grid)
            self.assertEqual(player.s.get(), 0x0200010F)
            dispatch.reset_mock()
        for grid, local in (((1537, 1024, 1), (1, 1, 1)), ((512, 512, 2), (1, 1, 1)),
                            ((1001, 1001, 1), (2, 1, 1)), ((1001, 1001, 1), (0, 0, 0))):
            player.s = stream(words(*grid, 0, 0))
            with self.assertRaisesRegex(ValueError, "dispatch"):
                player.gl(0xFC)
            dispatch.assert_not_called()

    def test_copy_image_aliases_remap_each_object_and_preserve_next_packet(self):
        player = Player.__new__(Player)
        player.current = 1
        for op in (0x140, 0x18C, 0x303):
            for src, dst, a, b in ((0x806F, 0x8C1A, 17, 23), (0x8D41, 0xDE1, 51, 23),
                                   (0x8513, 0x8D41, 17, 52), (0x8D41, 0x8D41, 51, 52)):
                with self.subTest(op=op, src=src, dst=dst):
                    player.ctx = SimpleNamespace(context=1, fn=Mock(), check=Mock(),
                                                 textures={1: 17, 2: 23}, rbos={1: 51, 2: 52})
                    xyz = (0, 1, 2, 0 if src == 0x8D41 else 3)
                    dest = (1, 4, 5, 6) if dst == 0x8C1A else (0, 4, 5, 0)
                    player.s = stream(words(1, src, *xyz, 2, dst, *dest, 65, 63, 1, 0, 0, 0x0200003C))
                    player.gl(op)
                    player.ctx.fn.assert_called_once_with("glCopyImageSubData", "uuiiiiuuiiiiiii")
                    player.ctx.fn.return_value.assert_called_once_with(a, src, *xyz, b, dst, *dest, 65, 63, 1)
                    self.assertEqual(player.s.get(), 0x0200003C)

    def test_copy_image_rejects_invalid_packets_before_dispatch(self):
        player = Player.__new__(Player)
        player.current = 1
        player.ctx = SimpleNamespace(context=1, fn=Mock(), check=Mock(), textures={1: 17}, rbos={2: 23})
        args = [1, 0xDE1, 0, 0, 0, 0, 2, 0x8D41, 0, 0, 0, 0, 65, 63, 1, 0, 0]
        for idx, value in ((0, 0), (1, 0x8D41), (7, 0xDE1), (7, 0xFFFF), (4, 0xFFFFFFFF),
                           (8, 0xFFFFFFFF), (14, 0xFFFFFFFF), (15, 1)):
            bad = args.copy()
            bad[idx] = value
            player.s = stream(words(*bad))
            with self.assertRaisesRegex(ValueError, "copy image"):
                player.gl(0x18C)
        player.s = stream(words(*args[:-1]))
        with self.assertRaisesRegex(ValueError, "truncated"):
            player.gl(0x140)
        player.ctx.fn.assert_not_called()

    def test_indexed_draw_buffer_state_and_blend_barriers(self):
        player = Player.__new__(Player)
        player.current = 1
        # PVRCarbon mixes OES enable calls with EXT blend state. MTKCarbon
        # records core calls, all with the same argument order and widths.
        for opcodes, name, fmt, args in (
            ((0x144, 0x1A4, 0x32B), "glDisablei", "uu", (0xBE2, 1)),
            ((0x148, 0x1A5, 0x32C), "glEnablei", "uu", (0xBE2, 2)),
            ((0x13B, 0x19F, 0x304), "glBlendEquationSeparatei", "uuu", (1, 0x800A, 0x8006)),
            ((0x13C, 0x1A0, 0x305), "glBlendEquationi", "uu", (2, 0x8006)),
            ((0x13D, 0x1A1, 0x306), "glBlendFuncSeparatei", "uuuuu", (3, 1, 0, 0x302, 0x303)),
            ((0x13E, 0x1A2, 0x307), "glBlendFunci", "uuu", (2, 0x304, 0x302)),
            ((0x13F, 0x1A3, 0x308), "glColorMaski", "ubbbb", (1, 0, 1, 0, 1)),
            ((0x13A,), "glBlendBarrier", "", ()),
            ((0x23C,), "glBlendBarrierKHR", "", ()),
        ):
            payload = struct.pack("<I4B", *args) if fmt == "ubbbb" else words(*args)
            for op in opcodes:
                with self.subTest(op=hex(op)):
                    player.ctx = SimpleNamespace(context=1, fn=Mock(), check=Mock(),
                                                 indexed_color_masks={}, binding={0x8824: 4}.__getitem__)
                    player.s = stream(payload + words(0, 0, 0x0200003C))
                    player.gl(op)
                    player.ctx.fn.assert_called_once_with(name, fmt)
                    player.ctx.fn.return_value.assert_called_once_with(*args)
                    self.assertEqual(player.s.get(), 0x0200003C)

    def test_indexed_enable_query_checks_live_state(self):
        player = Player.__new__(Player)
        player.current = 1
        for op in (0x156, 0x1A6, 0x32D):
            call = Mock(return_value=1)
            player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=call), check=Mock())
            player.s = stream(words(0xBE2, 2, 0, 0, 1, 0x0200003C))
            player.gl(op)
            call.assert_called_once_with(0xBE2, 2)
            self.assertEqual(player.s.get(), 0x0200003C)
            player.s = stream(words(0xBE2, 2, 0, 0, 0))
            with self.assertRaisesRegex(ValueError, "glIsEnabledi result differs"):
                player.gl(op)

    def test_draw_buffers_zero_count_and_null_pointer(self):
        player = Player.__new__(Player)
        player.current = 1
        for args in (words(0, 0, 0), words(0, PTR, 0, 0, 0)):
            player.ctx = SimpleNamespace(context=1, fn=Mock(), check=Mock())
            player.s = stream(args + words(0, 0, 0x0200003C))
            player.gl(0xA5)
            player.ctx.fn.assert_called_once_with("glDrawBuffers", "ip")
            player.ctx.fn.return_value.assert_called_once_with(0, None)
            self.assertEqual(player.s.get(), 0x0200003C)
        for bad in (words(1, 0, 0, 0, 0), words(0, 0, 0, 1, 0, 0x501),
                    words(2, PTR, 0, 1, 0, 0x8CE0, 0, 0), words(0, 0, 0)):
            player.ctx.fn.reset_mock()
            player.s = stream(bad)
            with self.assertRaises(ValueError):
                player.gl(0xA5)
            player.ctx.fn.assert_not_called()

    def link_player(self, message, *, linked=0, written=None, active=False):
        player = Player.__new__(Player)
        player.current = 1

        def query(program, pname, out):
            self.assertEqual(program, 31)
            out._obj.value = {0x8B82: linked, 0x8B84: len(message) + 1}[pname]

        def log(program, size, count, data):
            self.assertEqual((program, size), (31, len(message) + 1))
            count._obj.value = len(message) if written is None else written
            ctypes.memmove(data, message + b"\0", size)

        link = Mock()
        calls = {"glLinkProgram": link, "glGetProgramiv": query, "glGetProgramInfoLog": log}
        player.ctx = SimpleNamespace(
            context=1, objects={1: 31}, program_binary=b"cached", bound_program=int(active),
            uniform_locations={(1, 4): 8}, uniform_names={}, uniform_writes={31: {}}, uniform_arrays={},
            array_bindings={}, fn=lambda name, *_: calls[name], check=Mock(),
        )
        return player, link

    def test_failed_link_checks_driver_log_and_keeps_next_command(self):
        for message in (b"error: mismatched blocks\n", b"bad link"):
            for active in (False, True):
                player, link = self.link_player(message, active=active)
                player.s = stream(words(1, 0, 0, 2, 0x44D, len(message), 0)
                                  + message + bytes(-len(message) % 4) + words(0, 0x0200003C))
                player.gl(89)
                link.assert_called_once_with(31)
                self.assertEqual(player.s.get(), 0x0200003C)
                self.assertIsNone(player.ctx.program_binary)
                self.assertEqual(player.ctx.uniform_locations, {(1, 4): 8} if active else {})
                self.assertEqual(player.ctx.uniform_writes, {31: {}} if active else {})

    def test_failed_link_requires_actual_failure_and_same_diagnostic(self):
        for actual, kwargs, reason in (
            (b"fail", {"linked": 1}, "unexpectedly linked"),
            (b"fails", {}, "length mismatch"),
            (b"FAIL", {}, "diagnostic mismatch"),
            (b"fail", {"written": 3}, "diagnostic mismatch"),
        ):
            player, link = self.link_player(actual, **kwargs)
            player.s = stream(words(1, 0, 0, 2, 0x44D, 4, 0) + b"fail" + words(0))
            with self.assertRaisesRegex(ValueError, reason):
                player.gl(89)
            link.assert_called_once_with(31)

    def test_bad_link_packets_rejected_before_dispatch(self):
        for pkt in (
            words(1, 1, 0, 0x502), words(1, 0, 0, 2, 0x44B),
            words(1, 0, 0, 2, 0x44D, 0, 0, 0), words(1, 0, 0, 2, 0x44D, 1 << 20, 0),
            words(1, 0, 0, 2, 0x44D, 4, 0) + b"bad\0" + words(0),
            words(1, 0, 0, 2, 0x44D, 4, 0) + b"fail" + words(0x44E),
            words(1, 0, 0, 2, 0x44D, 4, 0) + b"fail",
        ):
            player, link = self.link_player(b"fail")
            player.s = stream(pkt)
            with self.assertRaises(ValueError):
                player.gl(89)
            link.assert_not_called()

    def test_successful_link_still_requires_driver_success(self):
        for linked in (0, 1):
            player, link = self.link_player(b"", linked=linked)
            player.s = stream(words(1, 0, 0, 2, 0x44C, 0, 0x0200003C))
            if linked:
                player.gl(89)
                self.assertEqual(player.s.get(), 0x0200003C)
            else:
                with self.assertRaisesRegex(ValueError, "program link failed"):
                    player.gl(89)
            link.assert_called_once_with(31)

    def test_program_binary_requires_identical_mesa_export_for_reload(self):
        player = Player.__new__(Player)
        player.current = 1
        binary = b"\x00abc\xff"
        fmt = 0x875F

        def info(program, query, out):
            self.assertEqual(program, 31)
            size = {0x8741: len(binary), 0x8B82: 1}[query]
            ctypes.cast(out, ctypes.POINTER(ctypes.c_int))[0] = size

        def export(program, capacity, size, kind, data):
            self.assertEqual((program, capacity), (31, 5))
            ctypes.cast(size, ctypes.POINTER(ctypes.c_int))[0] = len(binary)
            ctypes.cast(kind, ctypes.POINTER(ctypes.c_uint))[0] = fmt
            ctypes.memmove(data, binary, capacity)

        load = Mock()
        calls = {"glIsProgram": lambda _: True, "glGetProgramiv": info,
                 "glGetProgramBinary": export, "glProgramBinary": load}
        ctx = player.ctx = SimpleNamespace(
            context=1, objects={1: 31, 2: 32}, program_binary=None,
            uniform_locations={(1, 3): 4, (2, 5): 7}, uniform_names={}, uniform_writes={}, array_bindings={},
            uniform_arrays={},
            fn=lambda name, *_: calls[name], check=Mock()
        )
        get = struct.pack("<II4QIIQ", 1, 5, PTR, PTR, PTR, 0, 5, fmt, 5)
        put = struct.pack("<IIQQ", 1, fmt, PTR, 5)
        payload = binary + bytes(3)
        changed = binary[:-1] + b"\xfe" + bytes(3)
        trailer = words(5, 0, 0, 2, 0x44C, 0, 0x0200005C)
        player.s = stream(get + changed)
        with self.assertRaisesRegex(ValueError, "differs"):
            player.gl(0xBB)
        self.assertIsNone(ctx.program_binary)
        player.s = stream(get + payload + words(0x020000D1))
        player.gl(0xBB)
        self.assertEqual(player.s.get(), 0x020000D1)
        for data in (put + changed, words(2) + put[4:] + payload):
            player.s = stream(data + trailer)
            with self.assertRaisesRegex(ValueError, "does not match"):
                player.gl(0xD1)
        load.assert_not_called()
        player.s = stream(put + payload + trailer)
        player.gl(0xD1)
        load.assert_called_once_with(31, fmt, binary, 5)
        self.assertEqual(player.s.get(), 0x0200005C)
        self.assertEqual(ctx.uniform_locations, {(2, 5): 7})
        player.s = stream(put + payload + trailer)
        with self.assertRaisesRegex(ValueError, "missing local"):
            player.gl(0xD1)

    def test_uniform_query_checks_location_component_count_and_float_bits(self):
        player = Player.__new__(Player)
        player.current = 1
        header = struct.pack("<IIQQ", 1, 3, PTR, 0)
        for opcode, function, value in (
            (0x4B, "glGetUniformfv", 0x80000000),  # negative zero
            (0x4C, "glGetUniformiv", 0xFFFFFFFF),
        ):
            with self.subTest(opcode=opcode):
                def query(program, location, output):
                    self.assertEqual((program, location), (91, 7))
                    ctypes.memmove(output, words(value), 4)

                player.ctx = SimpleNamespace(
                    context=1, objects={1: 91}, uniform_locations={(1, 3): 7}, uniform_names={},
                    fn=Mock(return_value=query), check=Mock()
                )
                player.s = stream(header + words(1, 0, value, 0x0200005C))
                player.gl(opcode)
                self.assertEqual(player.s.get(), 0x0200005C)
                player.ctx.fn.assert_called_once_with(function, "uip")
                for invalid in (words(1, 0, 0), words(2, 0, value, 0), words(0, 0),
                                words(17, 0) + bytes(68)):
                    player.s = stream(header + invalid)
                    with self.assertRaises(ValueError):
                        player.gl(opcode)

    def test_fence_uses_live_handles_and_allows_reuse_only_after_delete(self):
        player = Player.__new__(Player)
        player.current = 1
        calls = {
            "glFenceSync": Mock(side_effect=[37, 49]),
            "glWaitSync": Mock(),
            "glClientWaitSync": Mock(return_value=0x911B),
            "glDeleteSync": Mock(),
        }
        player.ctx = SimpleNamespace(
            context=1, syncs={}, fn=lambda name, *_: calls[name], check=Mock()
        )
        token = 0xABCDEF0178123456
        ignored = (1 << 64) - 1

        def send(op, fmt, *args):
            player.s = stream(struct.pack("<" + fmt, *args) + words(0x0200005C))
            player.gl(op)
            self.assertEqual(player.s.get(), 0x0200005C)

        send(0xAA, "IIQQ", 0x9117, 0, 0, token)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            send(0xAA, "IIQQ", 0x9117, 0, 0, token)
        with self.assertRaisesRegex(ValueError, "invalid server wait"):
            send(0xF5, "QIQQ", token, 0, 10, 0)
        send(0xF5, "QIQQ", token, 0, ignored, 0)
        calls["glWaitSync"].assert_called_once_with(37, 0, ignored)
        send(0x9A, "QIQQI", token, 1, 10, 0, 0x911C)
        calls["glClientWaitSync"].assert_called_once_with(37, 1, 10)
        calls["glClientWaitSync"].return_value = 0x911D
        with self.assertRaisesRegex(ValueError, "client wait failed"):
            send(0x9A, "QIQQI", token, 0, 10, 0, 0x911A)
        send(0xA1, "QQ", token, 0)
        calls["glDeleteSync"].assert_called_once_with(37)
        with self.assertRaisesRegex(ValueError, "unknown or deleted"):
            send(0xF5, "QIQQ", token, 0, ignored, 0)
        send(0xAA, "IIQQ", 0x9117, 0, 0, token)
        self.assertEqual(player.ctx.syncs, {token: 49})

    def test_transform_feedback_varying_name_and_optional_length(self):
        def query(program, index, capacity, length, size, kind, name):
            self.assertEqual((program, index, capacity), (101, 0, 13))
            for out, value in ((length, 11), (size, 1), (kind, 0x8B52)):
                ctypes.cast(out, ctypes.POINTER(ctypes.c_uint))[0] = value
            name.value = b"gl_Position"

        player = Player.__new__(Player)
        player.current = 1
        player.ctx = SimpleNamespace(context=1, objects={1: 101},
                                     fn=Mock(return_value=query), check=Mock())
        for include_length in (0, 1):
            header = struct.pack("<III5Q", 1, 0, 13, include_length, PTR, PTR, PTR, 0)
            result = (words(1, 0, 11) if include_length else b"")
            result += words(1, 0, 1, 1, 0, 0x8B52, 13, 0)
            name = b"gl_Position\0".ljust(16, b"\0")
            player.s = stream(header + result + name + words(0x020000AF))
            player.gl(0xC2)
            self.assertEqual(player.s.get(), 0x020000AF)
            player.s = stream(header + result + b"X" + name[1:])
            with self.assertRaisesRegex(ValueError, "varying differs"):
                player.gl(0xC2)
            player.s = stream(header + result + name[:-1])
            with self.assertRaisesRegex(ValueError, "truncated"):
                player.gl(0xC2)

    def test_transform_feedback_query_compares_written_primitive_count(self):
        def query(obj, param, result):
            self.assertEqual((obj, param), (37, 0x8866))
            ctypes.cast(result, ctypes.POINTER(ctypes.c_uint))[0] = 5

        player = Player.__new__(Player)
        player.current = 1
        player.ctx = SimpleNamespace(context=1, queries={2: 37}, query_targets={2: 0x8C88},
                                     fn=Mock(return_value=query), check=Mock())
        header = struct.pack("<IIQQQ", 2, 0x8866, PTR, 0, 1)
        player.s = stream(header + words(5, 0x0200005C))
        player.gl(0xBC)
        self.assertEqual(player.s.get(), 0x0200005C)
        player.s = stream(header + words(4))
        with self.assertRaisesRegex(ValueError, "primitive count differs"):
            player.gl(0xBC)

    def test_occlusion_query_checks_final_value_but_not_availability(self):
        def query(obj, param, result):
            self.assertEqual((obj, param), (37, pname))
            ctypes.cast(result, ctypes.POINTER(ctypes.c_uint))[0] = 1

        player = Player.__new__(Player)
        player.current = 1
        player.ctx = SimpleNamespace(context=1, queries={2: 37}, query_targets={2: 0x8C2F},
                                     fn=Mock(return_value=query), check=Mock())
        for pname, expected in ((0x8866, 1), (0x8867, 0)):
            header = struct.pack("<IIQQQ", 2, pname, PTR, 0, 1)
            player.s = stream(header + words(expected, 0x0200005C))
            player.gl(0xBC)
            self.assertEqual(player.s.get(), 0x0200005C)
        pname = 0x8866
        player.s = stream(struct.pack("<IIQQQ", 2, pname, PTR, 0, 1) + words(0))
        with self.assertRaisesRegex(ValueError, "occlusion query result differs"):
            player.gl(0xBC)

    def test_integer_attribute_scalars_and_counted_vectors(self):
        # The signed and unsigned variants share their 32-bit payload.
        raw = words(0x80000000, 0xFFFFFFFF, 0, 0x7FFFFFFF)
        for code, suffix, fmt in ((0xF0, "i", "uiiii"), (0xF2, "ui", "uuuuu")):
            with self.subTest(code=code):
                player = Player.__new__(Player)
                player.current = 1
                call = Mock()
                player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=call), check=Mock())
                player.s = stream(words(2) + raw + words(0, 0, 0x02000028))
                player.gl(code)
                player.ctx.fn.assert_called_once_with("glVertexAttribI4" + suffix, fmt)
                call.assert_called_once_with(2, *struct.unpack("<4i" if code == 0xF0 else "<4I", raw))
                self.assertEqual(player.s.get(), 0x02000028)
                player.ctx.fn.reset_mock()
                call.reset_mock()
                player.s = stream(struct.pack("<IQQ", 2, PTR, 4) + raw + words(0, 0, 0x02000028))
                player.gl(code + 1)
                player.ctx.fn.assert_called_once_with("glVertexAttribI4" + suffix + "v", "up")
                self.assertEqual(call.call_args.args[0], 2)
                self.assertEqual(ctypes.string_at(call.call_args.args[1], 16), raw)
                self.assertEqual(player.s.get(), 0x02000028)

    def test_invalid_integer_attribute_vectors_fail_before_dispatch(self):
        for ptr, count, error in ((0, 4, 0), (PTR, 3, 0), (PTR, 5, 0), (PTR, 4, 1)):
            player = Player.__new__(Player)
            player.current = 1
            player.ctx = SimpleNamespace(context=1, fn=Mock(), check=Mock())
            player.s = stream(struct.pack("<IQQ", 2, ptr, count) + bytes(4 * count) + words(error, 0))
            with self.assertRaises(ValueError):
                player.gl(0xF1)
            player.ctx.fn.assert_not_called()

    def test_immutable_2d_attachment_extent(self):
        for opcode in (0xDB, 0x21E):
            with self.subTest(opcode=opcode):
                player = Player.__new__(Player)
                ctx = player.ctx = Context.__new__(Context)
                ctx.width, ctx.height, ctx.es3 = 160, 90, True
                ctx.levels_2d, ctx.attachments_2d, ctx.bindings = {}, {}, {}
                state = {0x8069: 7, 0x8CAA: 12, 0x0C02: 0x8CE1, 0x0D05: 4}
                attachment = {0x8CD0: 0x1702, 0x8CD2: 0}

                def get(key, ptr, state=state):
                    ctypes.cast(ptr, ctypes.POINTER(ctypes.c_int))[0] = state[key]

                def query(target, slot, key, ptr, attachment=attachment):
                    self.assertEqual((target, slot), (0x8CA8, 0x8CE1))
                    ctypes.cast(ptr, ctypes.POINTER(ctypes.c_int))[0] = attachment[key]

                storage = Mock()
                funcs = {
                    "glTexStorage2D": storage,
                    "glGetIntegerv": get,
                    "glGetFramebufferAttachmentParameteriv": query,
                }
                ctx.fn = lambda name, *_, funcs=funcs: funcs[name]
                # Attachment can precede allocation. Mips retain their actual
                # dimensions even after deletion and reuse of a texture name.
                ctx.attach_2d(0x8CA8, 0x8CE1, 7)
                player.s = stream(words(0x0DE1, 9, 0x8058, 256, 193, 0, 0))
                player.image(opcode)
                storage.assert_called_once_with(0x0DE1, 9, 0x8058, 256, 193)
                self.assertEqual(ctx.color_extent(), (256, 193))
                ctx.levels_2d[7] = {0: (2, 2)}
                attachment[0x8CD2] = 1
                self.assertEqual(ctx.color_extent(), (128, 96))
                with self.assertRaisesRegex(ValueError, "invalid RGBA8 read rectangle"):
                    ctx.read(1, 0, 128, 96)
                attachment[0x8CD2] = 8
                self.assertEqual(ctx.color_extent(), (1, 1))
                player.s = stream(words(0x0DE1, 10, 0x8058, 256, 193, 0, 0))
                with self.assertRaisesRegex(ValueError, "mip count"):
                    player.image(opcode)
                storage.assert_called_once()

    def test_array_read_layer_tracks_mip_and_detach(self):
        player = Player.__new__(Player)
        ctx = player.ctx = Context.__new__(Context)
        ctx.check = Mock()
        ctx.textures, ctx.levels_2d, ctx.attachments_2d = {1: 7}, {}, {}
        ctx.fn = Mock(return_value=Mock())
        ctx.binding = {0x8CAA: 12, 0x8C1D: 7}.__getitem__
        player.s = stream(words(0x8C1A, 2, 0x8058, 256, 256, 8, 0, 0))
        player.image(0x21F)
        for layer in range(8):
            player.s = stream(words(0x8CA8, 0x8CE0, 1, 1, layer, 0, 0))
            player.image(0xAC)
            self.assertIs(ctx.attachments_2d[12][0x8CE0], ctx.levels_2d[7])
            self.assertEqual(ctx.attachments_2d[12][0x8CE0], {0: (256, 256), 1: (128, 128)})
        player.s = stream(words(0x8CA8, 0x8CE0, 0, 0, 0, 0, 0))
        player.image(0xAC)
        self.assertFalse(ctx.attachments_2d[12])

    def test_storage_3d_core_and_ext_keep_array_depth(self):
        for opcode in (0xDC, 0x21F):
            with self.subTest(opcode=opcode):
                player = Player.__new__(Player)
                player.current = 1
                storage = Mock()
                player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=storage), check=Mock())
                player.ctx.binding = Mock(return_value=9)
                player.ctx.levels_2d = {}
                args = (0x8C1A, 1, 0x8CAD, 41, 13, 7)
                player.s = stream(words(*args, 0, 0, 0x0200005A))
                player.gl(opcode)
                player.ctx.fn.assert_called_once_with("glTexStorage3D", "uiuiii")
                player.ctx.binding.assert_called_once_with(0x8C1D)
                self.assertEqual(player.ctx.levels_2d[9], {0: (41, 13)})
                storage.assert_called_once_with(*args)
                self.assertEqual(player.s.get(), 0x0200005A)
                for depth in (0, 2049):
                    player.s = stream(words(*args[:-1], depth, 0, 0))
                    with self.assertRaisesRegex(ValueError, "extent"):
                        player.gl(opcode)
                # Only 3D textures shrink along Z. Array layers cannot add mips.
                player.s = stream(words(0x8C1A, 3, 0x8D48, 2, 2, 7, 0, 0))
                with self.assertRaisesRegex(ValueError, "mip count"):
                    player.gl(opcode)
                storage.assert_called_once()
                player.s = stream(words(0x806F, 3, 0x8058, 2, 2, 7, 0, 0))
                player.gl(opcode)
                storage.assert_called_with(0x806F, 3, 0x8058, 2, 2, 7)

    def test_half_float_oes_uploads_keep_type_and_validate_aligned_rows(self):
        player = Player.__new__(Player)
        player.current = 1
        for op, name in ((0x69, "glTexImage2D"), (0x6E, "glTexSubImage2D")):
            for fmt, bpp in ((0x1906, 2), (0x1909, 2), (0x190A, 4), (0x1907, 6), (0x1908, 8)):
                with self.subTest(op=op, fmt=fmt):
                    upload = Mock()
                    player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=upload), check=Mock(),
                                                 bindings={}, unpack_offsets=set(), unpack_alignment=8)
                    args = ((0x8516, 0, fmt, 3, 3, 0) if op == 0x69 else (0xDE1, 0, 1, 2, 3, 3))
                    args += (fmt, 0x8D61)
                    row = 3 * bpp
                    stride = (row + 7) & ~7
                    extent = 2 * stride + row
                    for length in (extent - 1, 3 * stride + 1, extent):
                        pixels = bytes(range(length))
                        player.s = stream(words(*args, PTR, 0, length, 0) + pixels + bytes(-length % 4)
                                          + words(0, 0, 0x0200003C))
                        if length != extent:
                            with self.assertRaisesRegex(ValueError, "texture upload extent"):
                                player.gl(op)
                            upload.assert_not_called()
                        else:
                            player.gl(op)
                            self.assertEqual(player.ctx.fn.call_args.args[0], name)
                            upload.assert_called_once_with(*args, pixels)
                            self.assertEqual(player.s.get(), 0x0200003C)

    def test_half_float_oes_rejects_integer_and_depth_formats(self):
        player = Player.__new__(Player)
        player.current = 1
        player.ctx = SimpleNamespace(context=1, fn=Mock(), check=Mock(), bindings={},
                                     unpack_offsets=set(), unpack_alignment=4)
        for fmt in (0x8D99, 0x1902, 0x84F9):
            player.s = stream(words(0x8516, 0, fmt, 1, 1, 0, fmt, 0x8D61, PTR, 0, 8, 0) + bytes(16))
            with self.assertRaisesRegex(ValueError, "invalid half-float OES"):
                player.gl(0x69)
        player.ctx.fn.assert_not_called()

    def test_integer_texture_upload_sizes_include_only_inter_row_padding(self):
        player = Player.__new__(Player)
        player.current = 1
        for fmt, kind, bpp in ((0x8228, 0x1403, 4), (0x8D98, 0x1400, 3),
                               (0x8D98, 0x1404, 12), (0x8D99, 0x8368, 4)):
            with self.subTest(fmt=fmt, kind=kind):
                upload = Mock()
                player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=upload), check=Mock(),
                                             bindings={}, unpack_offsets={}, unpack_alignment=4)
                args = (0x8C1A, 0, 0, 0, 0, 3, 2, 2, fmt, kind)
                row = 3 * bpp
                length = 3 * ((row + 3) & ~3) + row
                for n in (length - 1, length):
                    raw = bytes(range(n))
                    player.s = stream(words(*args, 1, 0, n, 0) + raw + bytes(-n % 4)
                                      + words(0, 0, 0x0200003C))
                    if n < length:
                        with self.assertRaisesRegex(ValueError, "texture upload extent"):
                            player.gl(0xDD)
                        upload.assert_not_called()
                    else:
                        player.gl(0xDD)
                        upload.assert_called_once_with(*args, raw)
                        self.assertEqual(player.s.get(), 0x0200003C)

    def test_stencil_array_upload_checks_each_layer_and_packet_padding(self):
        player = Player.__new__(Player)
        player.current = 1
        upload = Mock()
        player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=upload), check=Mock(),
                                     bindings={}, unpack_offsets={}, unpack_alignment=1)
        args = (0x8C1A, 0, 0, 0, 0, 3, 1, 3, 0x1901)
        raw = bytes(range(9))
        for kind, length in ((0x1401, 8), (0x1401, 10), (0x1406, 9)):
            player.s = stream(words(*args, kind, 1, 0, length, 0) + raw + bytes(3) + bytes(8))
            with self.assertRaisesRegex(ValueError, "upload"):
                player.gl(0xDD)
        upload.assert_not_called()
        player.s = stream(words(*args, 0x1401, 1, 0, 9, 0) + raw + bytes(3) + words(0, 0, 0x0200003C))
        player.gl(0xDD)
        upload.assert_called_once_with(*args, 0x1401, raw)
        self.assertEqual(player.s.get(), 0x0200003C)

    def test_pixel_pack_strided_read(self):
        state = {0xD05: 8, 0xD02: 3, 0xD03: 2, 0xD04: 1}
        ctx = SimpleNamespace(
            es3=True, binding=state.__getitem__, bindings={}, check=Mock()
        )
        # Two rows of RGBA8 with a 12-byte row length padded to 16.
        layout = pixel_pack(ctx, 2, 2, 4)
        self.assertEqual((layout.start, layout.stride, layout.extent), (36, 16, 60))
        src = bytes(range(layout.extent))
        self.assertEqual(layout.pixels(src), src[36:44] + src[52:60])
        with self.assertRaisesRegex(ValueError, "short"):
            layout.pixels(src[:-1])

        # A two-row normalized 16-bit image retains both bytes per channel.
        layout = pixel_pack(ctx, 2, 2, 8)
        self.assertEqual((layout.start, layout.stride, layout.extent), (56, 24, 96))
        src = bytes(range(layout.extent))
        self.assertEqual(layout.pixels(src), src[56:72] + src[80:96])

        # Read original 32-bit channels without converting their bit patterns.
        def read(x, y, w, h, fmt, typ, dest):
            self.assertEqual((fmt, typ), (0x1908, 0x1406))
            self.assertEqual(ctypes.sizeof(dest), 192)
            ctypes.memset(dest, 0xCD, ctypes.sizeof(dest))
            ctypes.memset(ctypes.addressof(dest) + 112, 0xFF, 32)
            ctypes.memset(ctypes.addressof(dest) + 160, 0x80, 32)

        ctx.fn = Mock(return_value=read)
        raw = client_pixels(ctx, (0, 0, 2, 2, 0x1908, 0x1406), 16)
        self.assertEqual(raw, bytes([255]) * 32 + bytes([128]) * 32)
        for key, invalid in ((0xD05, 3), (0xD02, 1), (0xD03, -1), (0xD04, 1 << 26)):
            with patch.dict(state, {key: invalid}), self.assertRaises(ValueError):
                pixel_pack(ctx, 2, 2, 4)

    def test_pbo_pack_span(self):
        state = {0xD05: 8, 0xD02: 3, 0xD03: 2, 0xD04: 1, 0x8CAA: 2, 0x0C02: 0x8CE0}
        player = Player.__new__(Player)
        c = player.ctx = SimpleNamespace(
            es3=True,
            bindings={0x88EB: 7},
            buffer_sizes={7: 59},
            pack_read=None,
            mapped=None,
            color_extent=lambda: (4, 4),
            binding=state.__getitem__,
            fn=Mock(),
        )
        layout = (0, 0, 2, 2, 0x1908, 0x1401)
        with self.assertRaisesRegex(ValueError, "PBO storage bounds"):
            player.pack_pixels(layout)
        c.fn.assert_not_called()
        c.buffer_sizes[7] = 60
        player.pack_pixels(layout)
        self.assertEqual(c.pack_read.packing.extent, 60)
        for length in (59, 61):
            player.s = stream(struct.pack("<IQQIQQQ", 0x88EB, 0, length, 1, 0, 1, 0))
            with self.assertRaisesRegex(ValueError, "invalid PBO mapping"):
                player.buffers(0xCF)

    def test_pbo_raw_control(self):
        # Two pixels. Use a noncanonical NaN, a sign bit and an unsigned value
        # so a numeric conversion or a comparison with tolerance would be wrong.
        raw = words(0x7FC01234, 0x80000000, 0xFFFFFFFF, 7) * 2
        mapped = ctypes.create_string_buffer(raw)
        target = 0x88EB

        def replay(
            fmt,
            typ,
            *,
            size=32,
            offset=0,
            rect=(0, 0, 2, 1),
            output=raw,
            compare=True,
            unmap=True,
            capacity=32,
            control_type=None,
        ):
            def read(x, y, w, h, fmt, typ, dst):
                if dst is not None:
                    ctypes.memmove(dst, output, min(len(output), ctypes.sizeof(dst)))

            funcs = {
                "glReadPixels": read,
                "glMapBufferRange": lambda *args: ctypes.addressof(mapped),
                "glUnmapBuffer": lambda *args: True,
            }
            ctx = SimpleNamespace(
                context=1,
                bindings={target: 7},
                buffer_sizes={7: capacity},
                buffer_data={7: bytearray(capacity)},
                index_bounds={7: {}},
                mapped=None,
                pack_read=None,
                color_extent=lambda: (4, 4),
                binding={0x0D05: 4, 0x8CAA: 9, 0x0C02: 0x8CE0}.__getitem__,
                fn=lambda key, *args: funcs[key],
                check=Mock(),
                close=Mock(),
            )
            with (
                patch("gles_play.Context", return_value=ctx),
                patch("gles_play._read", return_value=([b""], {})),
            ):
                player = Player("in-memory")
            player.current = 1
            player.s = stream(struct.pack("<6IQQ", 0, 0, 2, 1, fmt, typ, 0, 0))
            player.gl(92)
            # Poison the archived bytes. Only the live mapped pointer matters.
            player.s = stream(
                struct.pack("<IQQIQQQ", target, offset, size, 1, 0, 1, size)
                + bytes(size)
            )
            player.buffers(0xCF)
            self.assertEqual(ctx.buffer_data[7][:size], raw[:size])
            self.assertNotIn(7, ctx.index_bounds)
            if compare:
                ctx.bindings[target] = 0
                player.s = stream(
                    struct.pack("<6IQQQ", *rect, fmt, control_type or typ, 1, 0, 0)
                )
                player.gl(92)
                ctx.bindings[target] = 7
            if unmap:
                player.s = stream(struct.pack("<IQQI", target, 0, 0, 1))
                player.buffers(0x311)
            return player.run()

        self.assertEqual(replay(0x1908, 0x1403, size=16, capacity=16), [raw[:16]])
        with self.assertRaisesRegex(ValueError, "storage bounds"):
            replay(0x1908, 0x1403, size=16, capacity=15)
        for fmt, typ in ((0x1908, 0x1406), (0x8D99, 0x1404), (0x8D99, 0x1405)):
            self.assertEqual(replay(fmt, typ), [raw])
        for change, reason in (
            ({"size": 16}, "mapping"),
            ({"offset": 4}, "mapping"),
            ({"capacity": 16}, "storage bounds"),
            ({"rect": (1, 0, 2, 1)}, "geometry"),
            ({"rect": (0, 0, 1, 2)}, "geometry"),
            ({"control_type": 0x1405}, "format"),
            ({"output": bytes(32)}, "readback differ"),
            ({"compare": False}, "control readback"),
            ({"unmap": False}, "unmap"),
        ):
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(ValueError, reason),
            ):
                replay(0x8D99, 0x1404, **change)

    def test_clear_errors_require_invalid_arguments_and_driver_confirmation(self):
        player = Player.__new__(Player)
        player.current = 1
        clear = Mock()
        error = Mock(return_value=0x501)
        player.ctx = SimpleNamespace(context=1, check=Mock(), binding=lambda key: 8,
                                     fn=lambda name, *_: error if name == "glGetError" else clear)
        for op in (0x97, 0x98, 0x99):
            for slot in (-1, 8, 0):
                packet = struct.pack("<IiQQ", 0x1800, slot, 1, 4) + bytes(16)
                player.s = stream(packet + words(1, 0, 0x501, 0x0200003C, 0, 0, 0x501))
                if slot == 0:
                    with self.assertRaisesRegex(ValueError, "unexpected clear failure"):
                        player.gl(op)
                else:
                    player.gl(op)
                    self.assertEqual(player.s.get(), 0x0200003C)
                    self.assertEqual(clear.call_args.args[:2], (0x1800, slot))
        self.assertEqual(clear.call_count, 6)
        player.s = stream(words(0x1800, 0, 0, 1, 1, 0, 0x500))
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            player.gl(0x96)

    def test_clear_buffer_vectors(self):
        for op, suffix in ((0x97, "fv"), (0x98, "iv"), (0x99, "uiv")):
            player = Player.__new__(Player)
            player.current = 1
            clear = Mock()
            player.ctx = SimpleNamespace(
                context=1, fn=Mock(return_value=clear), check=Mock()
            )
            raw = words(40, 100, 50, 100)
            player.s = stream(struct.pack("<IIQQ", 0x1800, 0, 1, 4) + raw + bytes(8))
            player.gl(op)
            player.ctx.fn.assert_called_once_with("glClearBuffer" + suffix, "uip")
            self.assertEqual(clear.call_args.args[:2], (0x1800, 0))
            self.assertEqual(clear.call_args.args[2].raw[:16], raw)

    def test_active_uniforms_query_validates_indices_and_layout(self):
        player = Player.__new__(Player)
        player.current = 1

        def query(program, count, indices, pname, out):
            self.assertEqual((program, count, list(indices), pname), (101, 2, [3, 7], 0x8A3B))
            out[0], out[1] = 0, 16

        player.ctx = SimpleNamespace(context=1, objects={1: 101}, fn=Mock(return_value=query), check=Mock())
        header = struct.pack("<IIQQII", 1, 2, 1, 2, 3, 7)
        result = struct.pack("<IQQ", 0x8A3B, 1, 0)
        player.s = stream(header + result + words(2, 0, 0, 16, 0x200003C))
        player.gl(0xB3)
        self.assertEqual(player.s.get(), 0x200003C)
        player.ctx.fn.assert_called_once_with("glGetActiveUniformsiv", "uipup")
        player.ctx.check.assert_called_once()
        player.s = stream(header + result + words(2, 0, 0, 17))
        with self.assertRaisesRegex(ValueError, "layout differs"):
            player.gl(0xB3)
        # R2 captures just the first offset. The driver still writes both.
        player.s = stream(header + result + words(1, 0, 0, 0x200003C))
        player.gl(0xB3)
        self.assertEqual(player.s.get(), 0x200003C)
        self.assertEqual(player.ctx.check.call_count, 2)
        player.s = stream(header + result + words(1, 0, 16))
        with self.assertRaisesRegex(ValueError, "layout differs"):
            player.gl(0xB3)
        for data in (
            struct.pack("<IIQQI", 1, 2, 1, 1, 3),
            header + result + words(0, 0),
            struct.pack("<IIQQIII", 1, 3, 1, 3, 3, 7, 8) + result + words(2, 0, 0, 16),
            header + result + words(3, 0, 0, 16, 32),
            header + struct.pack("<IQQ", 0x8A3B, 1, 1),
        ):
            player.s = stream(data)
            with self.assertRaises(ValueError):
                player.gl(0xB3)

    def test_renderbuffer_storage_compares_recorded_error_and_preserves_next_call(self):
        for op, name, args in (
            (0x5E, "glRenderbufferStorage", (0x8D41, 0x1902, 64, 64)),
            (0xD4, "glRenderbufferStorageMultisample", (0x8D41, 2, 0x1902, 64, 64)),
        ):
            for expected, actual in ((0, 0), (0x500, 0x500), (0x500, 0x501), (0x500, 0), (0, 0x500)):
                with self.subTest(op=op, expected=expected, actual=actual):
                    player = Player.__new__(Player)
                    funcs = {name: Mock(), "glGetError": Mock(return_value=actual)}
                    player.ctx = SimpleNamespace(fn=lambda key, *rest: funcs[key])
                    tail = words(1, 0, expected) if expected else words(0, 0)
                    player.s = stream(words(*args) + tail + words(0x2000005))
                    if expected == actual:
                        player.image(op)
                        self.assertEqual(player.s.get(), 0x2000005)
                    else:
                        with self.assertRaisesRegex(ValueError, "storage error differs"):
                            player.image(op)
                    funcs[name].assert_called_once_with(*args)

    def test_invalid_storage_error_list_is_rejected_before_dispatch(self):
        for tail in (words(1, 0), words(2, 0, 0x500, 0x501), words(1, 0, 0)):
            player = Player.__new__(Player)
            player.ctx = SimpleNamespace(fn=Mock())
            player.s = stream(words(0x8D41, 0x1902, 64, 64) + tail)
            with self.assertRaises(ValueError):
                player.image(0x5E)
            player.ctx.fn.assert_not_called()

    def test_buffer_reallocated_via_copy_target(self):
        player = Player.__new__(Player)
        ctx = player.ctx = SimpleNamespace(
            bindings={0x8893: 17, 0x8F37: 17}, buffer_sizes={17: 8},
            index_bounds={17: {"cached": (1, 10)}}, buffer_data={17: b"abcdefgh"}, fn=Mock(),
        )
        player.s = stream(struct.pack("<IQQQ4sIQ", 0x8F37, 4, 1, 4, b"abcd", 0x88E4, 0))
        player.buffers(12)
        self.assertEqual(ctx.buffer_sizes, {17: 4})
        self.assertFalse(ctx.index_bounds)
        self.assertEqual(ctx.buffer_data[17], b"abcd")
        player.patch_buffer(0x8F37, 1, b"12")
        self.assertEqual(ctx.buffer_data[17], b"a12d")
        with self.assertRaisesRegex(ValueError, "upload range"):
            player.patch_buffer(0x8893, 3, b"00")

    def test_limit_query_checks_all_64_bits(self):
        player = Player.__new__(Player)
        player.current = 1
        actual = (1 << 40) + 123

        def query(pname, ptr):
            self.assertEqual(pname, 0x8A30)
            ctypes.cast(ptr, ctypes.POINTER(ctypes.c_int64))[0] = actual

        player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=query), check=Mock())
        for expected in (actual, 123):
            player.s = stream(struct.pack("<IQQQQ", 0x8A30, 1, 0, 1, expected))
            if expected == actual:
                player.gl(0xB8)
            else:
                with self.assertRaisesRegex(ValueError, "limit mismatch"):
                    player.gl(0xB8)

    def test_tessellation_and_geometry_limits_require_one_live_integer64_value(self):
        player = Player.__new__(Player)
        player.current = 1
        def query(pname, data):
            self.assertEqual(len(data), 1)
            data[0] = 32
        call = Mock(side_effect=query)
        player.ctx = SimpleNamespace(context=1, fn=Mock(return_value=call), check=Mock())
        for pname in (0x8E7D, 0x8E7E, 0x8E72, 0x8221, 0x8E1F, 0x90D8,
                      0x9123, 0x9124, 0x8DE0, 0x92D5, 0x8A32, 0x825E, 0x9317):
            player.s = stream(struct.pack("<IQQQq", pname, 1, 0, 1, 32))
            player.gl(0xB8)
            player.s = stream(struct.pack("<IQQQq", pname, 1, 0, 1, 32 + (1 << 32)))
            with self.assertRaisesRegex(ValueError, "limit mismatch"):
                player.gl(0xB8)
            call.reset_mock()
            player.s = stream(struct.pack("<IQQQqq", pname, 1, 0, 2, 32, 0))
            with self.assertRaises(ValueError):
                player.gl(0xB8)
            call.assert_not_called()

    def test_program_parameters_translate_ids_before_linking(self):
        player = Player.__new__(Player)
        player.current = 1
        parameter = Mock()
        player.ctx = SimpleNamespace(context=1, objects={4: 91}, fn=Mock(return_value=parameter), check=Mock())
        for pname, value in ((0x8258, 1), (0x8257, 0)):
            player.s = stream(words(4, pname, value, 0, 0, 0x02000059))
            player.gl(0xD2)
            player.ctx.fn.assert_called_with("glProgramParameteri", "uui")
            parameter.assert_called_with(91, pname, value)
            self.assertEqual(player.s.get(), 0x02000059)
        parameter.reset_mock()
        for fields in ((5, 0x8258, 1, 0, 0), (4, 0x8258, 2, 0, 0),
                       (4, 0x8258, 1, 1, 0), (4, 0xFFFF, 0, 0, 0)):
            player.s = stream(words(*fields))
            with self.assertRaises(ValueError):
                player.gl(0xD2)
        parameter.assert_not_called()

    def test_integer64_state_checks_every_component_and_object_mapping(self):
        player = Player.__new__(Player)
        player.current = 1
        state = {0x92BE: (-1, -1, -1, 1, 1, 1, 1, 1),
                 0x8D69: (1,), 0x8DB9: (1,), 0x0D3A: (1024, 2048), 0x0C23: (1, 0, 0, 1),
                 0x0BA2: (-5, 7, 32, 13), 0x8894: (42,), 0x86A3: (8, 9, 10)}

        def query(pname, data):
            self.assertEqual(len(data), len(state[pname]))
            data[:] = state[pname]

        c = player.ctx = SimpleNamespace(context=1, buffers={3: 42}, check=Mock(),
                                       binding=Mock(return_value=3), fn=Mock(return_value=query))

        def run(pname, values, out=1, errors=0):
            player.s = stream(struct.pack("<IQQQ", pname, out, errors, len(values))
                              + struct.pack("<" + "q" * len(values), *values))
            player.gl(0xB8)

        for pname, values in state.items():
            run(pname, (3,) if pname == 0x8894 else values)
        c.binding.assert_called_once_with(0x86A2)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            run(0x0C23, (1, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "mismatch"):
            run(0x92BE, state[0x92BE][:-1] + (0,))
        c.fn.reset_mock()
        for pname, values in [(0x92BE, (1,) * 7), (0x8D69, (1, 0)), (0x0C23, (0,)), (0x86A3, (8, 9)),
                              (0x8894, (99,)), (0xFFFF, (0,))]:
            with self.subTest(pname=pname), self.assertRaises(ValueError):
                run(pname, values)
        for out, errors in ((0, 0), (1, 1)):
            with self.assertRaises(ValueError):
                run(0x8D69, (0,), out, errors)
        c.binding.return_value = 4097
        with self.assertRaisesRegex(ValueError, "format count"):
            run(0x86A3, ())
        c.fn.assert_not_called()
        c.fn.return_value = lambda pname, data: None
        with self.assertRaisesRegex(ValueError, "mismatch"):
            run(0x8D69, (0,))

    def test_integer64_sample_state_and_resource_bindings(self):
        player = Player.__new__(Player)
        player.current = 1
        states = {0x8E51: 1, 0x92E0: 0, 0x8E5E: -8, 0x90DE: 1 << 35,
                  0x8C2A: 43, 0x8C2C: 81, 0x90D3: 43, 0x9105: 81}

        def query(pname, out):
            self.assertEqual(len(out), 1)
            out[0] = states[pname]

        player.ctx = SimpleNamespace(context=1, textures={7: 81}, buffers={7: 43},
                                     fn=Mock(return_value=query), check=Mock())
        for pname, value in states.items():
            recorded = 7 if value in (43, 81) else value
            player.s = stream(struct.pack("<IQQQq", pname, 1, 0, 1, recorded))
            player.gl(0xB8)
        for pname, wrong in ((0x8E51, 0), (0x90DE, 0), (0x8C2C, 43)):
            player.s = stream(struct.pack("<IQQQq", pname, 1, 0, 1, wrong))
            with self.assertRaisesRegex(ValueError, "mismatch|unknown 64-bit binding"):
                player.gl(0xB8)

    def test_pipeline_stage_mapping_query_and_current_program_precedence(self):
        p = Player.__new__(Player)
        p.current = 1
        c = p.ctx = Context()
        c.context, c.pipelines, c.objects = 1, {7: 87}, {3: 33, 4: 44}
        c.uniform_locations = {(3, 0): 11, (4, 0): 12}
        c.check = Mock()
        calls = {name: Mock() for name in ("glActiveShaderProgram", "glBindProgramPipeline",
                 "glUseProgramStages", "glValidateProgramPipeline", "glUniform1f")}
        calls["glGetProgramPipelineiv"] = lambda pipe, pname, out: setattr(out._obj, "value", 33)
        c.fn = lambda name, *_: calls[name]

        def issue(op, *payload):
            p.s = stream(words(*payload, 0x0200003C))
            p.gl(op)
            self.assertEqual(p.s.get(), 0x0200003C)

        issue(0xF8, 7, 0, 0)
        issue(0x134, 7, 1, 3, 0, 0)
        calls["glUseProgramStages"].assert_called_once_with(87, 1, 33)
        issue(0x135, 7, 0, 0)
        calls["glValidateProgramPipeline"].assert_called_once_with(87)
        issue(0xF6, 7, 3, 0, 0)
        calls["glActiveShaderProgram"].assert_called_once_with(87, 33)
        issue(0x107, 7, 0x8259, 1, 0, 0, 0, 1, 0, 3)
        issue(0x6F, 0, 0x3F800000, 0, 0)
        calls["glUniform1f"].assert_called_with(11, 1.0)
        c.bound_program = 4
        issue(0x6F, 0, 0x3F800000, 0, 0)
        calls["glUniform1f"].assert_called_with(12, 1.0)
        for op, args in ((0x134, (7, 1, 5, 0, 0)), (0xF6, (9, 3, 0, 0)),
                         (0x107, (7, 0x8259, 1, 0, 0, 0, 1, 0, 4))):
            with self.assertRaises(ValueError):
                issue(op, *args)

    def test_create_shader_program_source_and_link_table(self):
        p = Player.__new__(Player)
        p.current = 1
        c = p.ctx = Context()
        c.context, c.check = 1, Mock()
        create = Mock(return_value=31)
        c.fn = Mock(return_value=create)
        p.link_matches = Mock(return_value=True)
        header = words(0x8B31, 1, 1, 0, 1, 0, 1, 0, 4, 0)
        trailer = words(0, 0, 3, 2, 0x44C, 0, 0x0200003C)
        p.s = stream(header + b"code" + trailer)
        p.gl(0xFA)
        self.assertEqual(p.s.get(), 0x0200003C)
        self.assertEqual(create.call_args.args[2][0], b"code")
        self.assertEqual(c.objects[3], 31)
        p.link_matches.assert_called_once_with(31, [])
        p.s = stream(header + b"c\0de" + trailer)
        with self.assertRaises(ValueError):
            p.gl(0xFA)
        create.assert_called_once()

    def test_program_pipeline_binding_query_tracks_reused_names(self):
        player = Player.__new__(Player)
        player.current = 1
        names = iter((81, 95))
        bind = Mock()
        deleted = []
        functions = {
            "glGenProgramPipelines": lambda n, out: out.__setitem__(0, next(names)),
            "glBindProgramPipeline": bind,
            "glGetInteger64v": lambda pname, out: out.__setitem__(0, bind.call_args.args[0]),
            "glDeleteProgramPipelines": lambda n, ids: deleted.extend(ids),
        }
        player.ctx = SimpleNamespace(context=1, pipelines={}, active_programs={}, bound_pipeline=0, check=Mock(),
                                     fn=lambda name, fmt: functions[name])
        for live in (81, 95):
            player.s = stream(words(1, 1, 0, 0, 0, 1, 0, 7))
            player.gl(0x101)
            player.s = stream(words(7, 0, 0))
            player.gl(0xF8)
            bind.assert_called_with(live)
            player.s = stream(struct.pack("<IQQQq", 0x825A, 1, 0, 1, 7))
            player.gl(0xB8)
            player.s = stream(words(1, 1, 0, 1, 0, 7, 0, 0))
            player.gl(0xFB)
            self.assertFalse(player.ctx.pipelines)
            player.s = stream(words(7, 0, 0))
            with self.assertRaisesRegex(ValueError, "unknown ProgramPipeline"):
                player.gl(0xF8)
        self.assertEqual(deleted, [81, 95])
        player.s = stream(words(0, 0, 0))
        player.gl(0xF8)
        bind.assert_called_with(0)

    def test_shader_list_after_delete_before_detach(self):
        player = Player.__new__(Player)

        def query(program, limit, count, ids):
            self.assertEqual((program, limit), (101, 2))
            ctypes.cast(count, ctypes.POINTER(ctypes.c_int32))[0] = 1
            ids[0] = 102

        player.ctx = SimpleNamespace(objects={1: 101, 2: 102}, fn=Mock(return_value=query))
        for name in (2, 3):
            player.s = stream(struct.pack("<IIQQQIQI", 1, 2, 1, 1, 0, 1, 1, name))
            if name == 2:
                player.shader(0x38)
            else:
                with self.assertRaisesRegex(ValueError, "attached shader mismatch"):
                    player.shader(0x38)

    def test_packed_2101010_is_one_word_per_vertex(self):
        for typ in (0x8D9F, 0x8368):
            with self.subTest(typ=typ):
                self.assertEqual(attribute_bytes(4, typ), 4)
                player = Player.__new__(Player)
                player.current = 1
                bind, draw = Mock(), Mock()
                funcs = {"glVertexAttribPointer": bind, "glDrawArrays": draw}
                player.ctx = SimpleNamespace(context=1, arrays={}, enabled={0}, bindings={},
                                             vao=0, divisors={}, check=Mock(),
                                             fn=lambda name, fmt: funcs[name])
                player.s = stream(words(0, 4, typ, 1, 17, PTR, 0, 0, 0))
                player.gl(0x8C)
                # Two skipped vertices, six packed words, no stride padding.
                raw = bytes(range(24))
                header = struct.pack("<IIIQIQQ", 4, 2, 6, 1, 0, 8, len(raw))
                player.s = stream(header + raw + words(0, 0, 0x0200003C))
                player.draw(40)
                self.assertEqual(bind.call_args.args[:5], (0, 4, typ, 1, 0))
                self.assertEqual(bind.call_args.args[5].raw[:32], bytes(8) + raw)
                draw.assert_called_once_with(4, 2, 6)
                self.assertEqual(player.s.get(), 0x0200003C)

    def test_invalid_packed_attribute_is_rejected_before_binding(self):
        player = Player.__new__(Player)
        player.current = 1
        player.ctx = SimpleNamespace(context=1, arrays={}, bindings={0x8892: 1}, fn=Mock())
        for typ in (0x8D9F, 0x8368):
            for components in (1, 2, 3):
                player.s = stream(words(0, components, typ, 0, 16, 0, 0, 0, 0))
                with self.assertRaisesRegex(ValueError, "four components"):
                    player.gl(0x8C)
            player.s = stream(words(0, 4, typ, 16, 0, 0, 0, 0))
            with self.assertRaisesRegex(ValueError, "integer attribute type"):
                player.gl(0xF4)
        self.assertEqual(player.ctx.arrays, {})
        player.ctx.fn.assert_not_called()

    def test_packed_client_attribute(self):
        # GL_BYTE x 2, stride 17, first 7, count 5. Only 10 bytes
        # follow a 14-byte logical prefix in the capture.
        player = Player.__new__(Player)
        bind = Mock()
        draw = Mock()
        funcs = {"glVertexAttribPointer": bind, "glDrawArrays": draw}
        player.ctx = SimpleNamespace(
            arrays={0: (2, 0x1400, 1, 17, 0, 0)}, enabled={0}, bindings={},
            vao=0, divisors={}, fn=lambda name, fmt: funcs[name],
        )

        def packet(skip, size):
            data = bytes(range(size))
            return stream(struct.pack("<IIIQIQQ", 0, 7, 5, 1, 0, skip, size)
                          + data + bytes(-size % 4) + bytes(8))

        player.s = packet(14, 10)
        player.draw(40)
        self.assertEqual(bind.call_args.args[:5], (0, 2, 0x1400, 1, 0))
        self.assertEqual(bind.call_args.args[5].raw[:24], bytes(14) + bytes(range(10)))
        draw.assert_called_once_with(0, 7, 5)
        for skip, size in ((13, 12), (16, 10), (14, 8), (14, 9)):
            player.s = packet(skip, size)
            with self.assertRaisesRegex(ValueError, "client array bounds"):
                player.draw(40)
        self.assertEqual(draw.call_count, 1)

    def test_geometry_program_query_values_and_inline_errors(self):
        player = Player.__new__(Player)
        player.current = 1
        values = {0x8916: 1, 0x8917: 4, 0x8918: 0, 0x887F: 2}

        def query(program, pname, output):
            self.assertEqual(program, 31)
            ctypes.memmove(output, words(values[pname]), 4)

        error = Mock(return_value=0)
        info = Mock(side_effect=query)
        calls = {("glGetProgramiv", "uup"): info, ("glGetError", "", ctypes.c_uint): error}
        player.ctx = SimpleNamespace(context=1, objects={1: 31}, check=Mock(),
                                     fn=lambda *signature: calls[signature])
        for pname, value in values.items():
            with self.subTest(pname=hex(pname)):
                header = struct.pack("<IIQ", 1, pname, PTR)
                error.return_value = 0
                player.s = stream(header + words(0, 0, 1, 0, value, 0x0200003C, 0, 0, 0))
                player.gl(0x41)
                self.assertEqual(player.s.get(), 0x0200003C)
                # INVALID_OPERATION carries no output count or value.
                error.return_value = 0x502
                for tail in (words(0x0200003C, 0, 0, 0x502), words(0x0200001E)):
                    player.s = stream(header + words(1, 0, 0x502) + tail)
                    player.gl(0x41)
                    self.assertEqual(player.s.take(len(tail)), tail)
        self.assertEqual(info.call_count, 3 * len(values))

        header = struct.pack("<IIQ", 1, 0x8916, PTR)
        for actual, payload in (
            (0, words(0, 0, 1, 0, 2)), (0, words(0, 0, 2, 0, 1, 1)),
            (0, words(1, 0, 0x502)), (0x502, words(0, 0, 1, 0, 1)),
            (0x502, words(1, 0, 0x502, 0x0200003C, 0, 0, 0)),
            (0x501, words(1, 0, 0x501)), (0x502, words(2, 0, 0x502, 0x502)),
        ):
            error.return_value = actual
            player.s = stream(header + payload)
            with self.subTest(actual=actual, payload=payload), self.assertRaises(ValueError):
                player.gl(0x41)

    def test_geometry_and_tessellation_shaders_use_live_ids(self):
        player = Player.__new__(Player)
        for stage in (0x8DD9, 0x8E88, 0x8E87):
            create = Mock(return_value=11)
            player.ctx = SimpleNamespace(objects={}, fn=Mock(return_value=create), shaders_without_bindings={11})
            player.s = stream(words(stage, 0, 0, 7, 0x02000062))
            player.shader(26)
            create.assert_called_once_with(stage)
            self.assertEqual(player.ctx.objects, {7: 11})
            self.assertFalse(player.ctx.shaders_without_bindings)
            self.assertEqual(player.s.get(), 0x02000062)
        player.s = stream(words(0x8E72, 0, 0, 7))
        with self.assertRaisesRegex(ValueError, "unsupported shader stage"):
            player.shader(26)
        self.assertEqual(create.call_count, 1)

    def test_patch_vertices_precede_patch_draw_and_restore_default(self):
        player = Player.__new__(Player)
        player.current = 1
        calls = []
        def resolve(name, fmt):
            return lambda *args: calls.append((name, args))
        player.ctx = SimpleNamespace(context=1, fn=resolve, check=Mock(), arrays={},
                                     enabled=set(), bindings={}, divisors={}, vao=0)
        player.s = stream(words(0x8E72, 2, 0, 0, 0x02000028, 14, 0, 100, 0, 0, 0, 0,
                                0x02000212, 0x8E72, 3, 0, 0))
        player.gl(0x212)
        self.assertEqual(player.s.get(), 0x02000028)
        player.draw(40)
        self.assertEqual(player.s.get(), 0x02000212)
        player.gl(0x212)
        self.assertEqual(calls, [("glPatchParameteri", (0x8E72, 2)),
                                 ("glDrawArrays", (14, 0, 100)),
                                 ("glPatchParameteri", (0x8E72, 3))])
        self.assertFalse(player.s.ready())

    def test_recorded_compile_failure_must_reproduce(self):
        player = Player.__new__(Player)
        # Mock compiler leaves the initialized GL_COMPILE_STATUS at zero.
        player.ctx = SimpleNamespace(objects={5: 23}, fn=Mock())
        for status in (0, 1, 2):
            player.s = stream(struct.pack("<IQIQ", 5, 0, status, 3) + b"err" + bytes(1))
            if status:
                with self.assertRaisesRegex(ValueError, "compilation status"):
                    player.shader(20)
            else:
                player.shader(20)

    def test_vertex_element_width(self):
        for typ, width in ((0x1400, 1), (0x1401, 1), (0x1402, 2), (0x1403, 2),
                           (0x140B, 2), (0x1406, 4), (0x140C, 4)):
            for components in (1, 2, 3, 4):
                self.assertEqual(attribute_bytes(components, typ), components * width)
        with self.assertRaisesRegex(ValueError, "unsupported attribute type"):
            attribute_bytes(2, 0xFFFF)

    def test_array_padding(self):
        s = stream(struct.pack("<Q", 3) + b"abc\0" + words(123))
        self.assertEqual(s.blob(), b"abc")
        self.assertEqual(s.get(), 123)
        with self.assertRaisesRegex(ValueError, "truncated"):
            stream(struct.pack("<Q", 3) + b"abc").blob()
        with self.assertRaisesRegex(ValueError, "oversized"):
            stream(struct.pack("<Q", 1 << 32)).blob(4)

    def test_external_arrays_in_uid_order(self):
        token = b"\xff" * 8
        s = stream(token * 3, {91: words(3) + b"xyz", 4: words(4, 42)})
        self.assertEqual(s.blob(4), words(42))
        with self.assertRaisesRegex(ValueError, "external GLES array size"):
            s.blob(4)
        with self.assertRaisesRegex(ValueError, "missing external"):
            s.blob()

    def test_require_rgba8(self):
        rgb = words(0x3024, 8, 0x3023, 8, 0x3022, 8)
        with self.assertRaisesRegex(ValueError, "RGBA8"):
            setup(160, 90, 3, rgb)
        self.assertTrue(setup(160, 90, 3, rgb + words(0x3021, 8)))

    def test_typed_readbacks(self):
        start = words(0x104, 160, 90, 3)
        with self.assertRaisesRegex(ValueError, "zero length"):
            encode(start + words(0x103, 0), 1)
        with self.assertRaisesRegex(ValueError, "surface with clear or draw"):
            encode(start + words(0x100, 160, 90, 3, 1), 1)
        with self.assertRaisesRegex(ValueError, "without a recorded draw"):
            encode(start + words(0x103, 4), 1)

    def test_unpack_state_query_does_not_enable_strided_uploads(self):
        player = Player.__new__(Player)
        player.current = 1
        ctx = player.ctx = SimpleNamespace(context=1, es3=True, bindings={}, unpack_offsets=set(),
                                           binding=Mock(return_value=0), fn=Mock(), check=Mock())
        def set_length(n):
            player.s = stream(struct.pack("<IiQ", 0xCF2, n, 0))
            player.gl(90)
        set_length(17)
        tex = words(0x0DE1, 0, 0x1908, 0, 0, 0, 0x1908, 0x1401)
        player.s = stream(tex + bytes(16))
        player.image(105)
        for ptr, pbo in ((1, 0), (0, 9)):
            ctx.bindings[0x88EC] = pbo
            player.s = stream(tex + struct.pack("<QQ", ptr, 0))
            with self.assertRaisesRegex(ValueError, "unpack layout"):
                player.image(105)
        set_length(0)
        self.assertFalse(ctx.unpack_offsets)
        with self.assertRaisesRegex(ValueError, "invalid unpack"):
            set_length(-1)

    def test_buffer_query_reads_require_real_map_lengths_and_access_flags(self):
        config = words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        start = words(0x101) + config + words(0x104, 160, 90, 3)
        def packet(payload):
            return words(0x102, len(payload)) + payload
        def read(target, width=16, flags=1):
            buf = struct.pack("<IIQQIQQQ", 0x020000CF, target, 0, width, 1, 0, PTR, 0)
            query = struct.pack("<IIIQQQI", 0x0200003B, target, 0x911F, PTR, 0, 1, flags)
            unmap = struct.pack("<IIQQI", 0x02000311, target, 0, 0, 1)
            return packet(buf) + words(0x103, width) + packet(query) + packet(unmap)
        partial = start + read(0x8892) + read(0x8F36) + read(0x8C8E)
        full = partial + read(0x8A11)
        self.assertEqual(encode(full, 4, state_maps=True)[1:], (64, False))
        with self.assertRaisesRegex(ValueError, "without a recorded draw"):
            encode(full, 4)
        for suffix in (b"", read(0x8892), read(0x8A11, 8), read(0x8A11, flags=2)):
            with self.assertRaisesRegex(ValueError, "state map|buffer state"):
                encode(partial + suffix, 4, state_maps=True)

    def test_uploaded_attachment_before_draw_and_srgb_state(self):
        config = words(0x101) + words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        rect = words(160, 90, 3, 0, 0, 128, 128, 128, 128)
        read = words(0x10B) + rect
        payload, size, compute = encode(config + words(42, 0x8DB9) + read + words(38, 0x8DB9) + read, 2)
        self.assertEqual((size, compute), (2 * 128 * 128 * 4, False))
        self.assertIn(words(0x0200002A, 0x8DB9, 0, 0, 0x0200005C), payload)
        self.assertIn(words(0x02000026, 0x8DB9, 0, 0, 0x0200005C), payload)
        with self.assertRaisesRegex(ValueError, "clear or draw"):
            encode(config + words(0x107) + rect, 1)
        with self.assertRaisesRegex(ValueError, "rectangle"):
            encode(config + read[:-4] + words(127), 1)

    def test_read_format_pair_needs_both_one_pixel_probes(self):
        config = words(0x101) + words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        red = words(0x106, 160, 90, 3, 0, 0, 1, 1)
        blue = words(0x108, 160, 90, 3, 0, 0, 1, 1, 160, 90)
        payload, size, compute = encode(config + red + blue, 2, format_probe=True)
        self.assertEqual((size, compute), (8, False))
        self.assertNotIn(egl(20, "QQII", DISPLAY, SURFACE, OK, 1), payload)
        with self.assertRaisesRegex(ValueError, "clear or draw"):
            encode(config + red + blue, 2)
        for log in (blue + red, red + red, red + words(0x106, 160, 90, 3, 0, 0, 1, 2)):
            with self.assertRaises(ValueError):
                encode(config + log, 2, format_probe=True)

    def test_mixed_framebuffer_keeps_read_order_without_swaps(self):
        config = words(0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8).ljust(264, b"\0")
        draw = words(0x102, 24, 0x02000028, 4, 0, 3, 0, 0)
        prefix = words(0x101) + config + draw
        rgba8 = words(0x100, 2, 2, 3, 1)
        def read(typ):
            return struct.pack("<7IQQQ", 0x0200005C, 0, 0, 2, 2, 0x1908, typ, PTR, 0, 0)
        fp = read(0x1406)
        typed = words(0x104, 2, 2, 3, 0x102, len(fp)) + fp + words(0x103, 64)
        swap = egl(20, "QQII", DISPLAY, SURFACE, OK, 1)
        normalized = read(0x1401)
        for log, expected in ((rgba8 + typed, normalized + fp), (typed + rgba8, fp + normalized)):
            payload, size, compute = encode(prefix + log, 2)
            self.assertEqual(size, 80)
            self.assertFalse(compute)
            self.assertIn(expected, payload)
            self.assertNotIn(swap, payload)
        with self.assertRaisesRegex(ValueError, "unsupported present"):
            encode(prefix + typed + words(0x100, 2, 2, 3, 0), 2)

    def test_reject_unsupported_inputs(self):
        dispatch = words(0x102, 24, 0x020000FC, 1, 1, 1, 0, 0)
        draw = words(0x102, 24, 0x02000028, 4, 0, 3, 0, 0)
        with self.assertRaisesRegex(ValueError, "mixed graphics and compute"):
            encode(dispatch + draw, 1)
        with self.assertRaisesRegex(ValueError, "invalid GLES packet"):
            encode(dispatch[:-4], 1)
        with self.assertRaisesRegex(ValueError, "unsupported GLES"):
            encode(words(0xFFFFFFFF) + draw, 1)
