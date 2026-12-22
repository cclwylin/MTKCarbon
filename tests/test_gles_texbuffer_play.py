"""ES 3.2 buffer textures, mapped uploads, readbacks and scalar level queries."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


TARGET = 0x8C2A


class TextureBufferReplayTests(unittest.TestCase):
    def setUp(self):
        self.calls = {}
        self.live = {0x8C2C: 31, 0x919F: 16, TARGET: 81}
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.player.ssbo = []
        self.player.mixed = False
        self.player.ctx = SimpleNamespace(
            context=1, check=Mock(), binding=self.live.get, bindings={TARGET: 7},
            textures={3: 31}, buffers={7: 81}, buffer_sizes={7: 128}, mapped=None,
            index_bounds={7: 123}, buffer_data={7: bytearray(128)},
            fn=lambda name, *args: self.calls.setdefault(name, Mock()),
        )

    def call(self, op, raw):
        stream = self.player.s = Stream.__new__(Stream)
        stream.data, stream.pos = raw, 0
        self.player.gl(op)
        self.assertEqual(stream.pos, len(raw))

    def test_named_buffer_is_independent_of_generic_binding(self):
        self.player.ctx.bindings[TARGET] = 0
        self.call(0x21B, struct.pack("<IIIQ", TARGET, 0x8229, 7, 0))
        self.calls["glTexBuffer"].assert_called_once_with(TARGET, 0x8229, 81)
        self.call(0x21C, struct.pack("<IIIqqQ", TARGET, 0x8058, 7, 16, 111, 0))
        self.calls["glTexBufferRange"].assert_called_once_with(TARGET, 0x8058, 81, 16, 111)

    def test_invalid_view_never_reaches_driver(self):
        for key, offset, size in ((8, 0, 32), (7, 0, 0), (7, -16, 32), (7, 4, 16), (7, 16, 113)):
            with self.subTest(key=key, offset=offset, size=size), self.assertRaises(ValueError):
                self.call(0x21C, struct.pack("<IIIqqQ", TARGET, 0x8058, key, offset, size, 0))
        self.live[0x8C2C] = 0
        with self.assertRaises(ValueError):
            self.call(0x21B, struct.pack("<IIIQ", TARGET, 0x8229, 7, 0))
        self.assertEqual(self.calls, {})

    def test_queries_validate_live_binding_and_scalar_writes(self):
        for op, fn, fmt in ((0x10C, "glGetTexLevelParameterfv", "f"), (0x10D, "glGetTexLevelParameteriv", "i")):
            def write(target, level, pname, out):
                out._obj.value = 81

            self.calls[fn] = write
            self.call(op, struct.pack("<IiIQQQ" + fmt, TARGET, 0, 0x8C2D, 1, 0, 1, 7))
            self.calls[fn] = Mock()
            with self.assertRaisesRegex(ValueError, "differs"):
                self.call(op, struct.pack("<IiIQQQ" + fmt, TARGET, 0, 0x919D, 1, 0, 1, 0))
            with self.assertRaisesRegex(ValueError, "length"):
                self.call(op, struct.pack("<IiIQQQ", TARGET, 0, 0x919E, 1, 0, 2))

    def test_level_queries_compare_one_live_scalar_at_the_requested_mip(self):
        for op, name, fmt, target, level, prop, value in (
            (0x10C, "glGetTexLevelParameterfv", "f", 0xDE1, 3, 0x9106, 0),
            (0x10D, "glGetTexLevelParameteriv", "i", 0x806F, 2, 0x8071, 8),
            (0x10D, "glGetTexLevelParameteriv", "i", 0x8515, 1, 0x805C, 8),
            (0x10C, "glGetTexLevelParameterfv", "f", 0x9102, 0, 0x9106, 4),
        ):
            def write(t, mip, pname, out):
                self.assertEqual((t, mip, pname), (target, level, prop))
                self.assertIsInstance(out._obj, C.c_float if fmt == "f" else C.c_int)
                out._obj.value = value

            self.calls[name] = write
            args = struct.pack("<IiIQQQ", target, level, prop, 1, 0, 1)
            self.call(op, args + struct.pack("<" + fmt, value))
            with self.assertRaisesRegex(ValueError, "differs"):
                self.call(op, args + struct.pack("<" + fmt, value + 1))

    def test_invalid_level_queries_never_reach_driver(self):
        for target, level, prop in ((0xDE1, -1, 0x9106), (0xDE1, 15, 0x9106), (0xDE1, 0, 0),
                                    (0x8513, 0, 0x9106), (0x9100, 1, 0x9106), (TARGET, 1, 0x9106)):
            with self.assertRaisesRegex(ValueError, "parameters"):
                self.call(0x10C, struct.pack("<IiIQQQf", target, level, prop, 1, 0, 1, 0))
        self.assertEqual(self.calls, {})

    def mapped(self, initial=b"abcd", offset=4):
        storage = C.create_string_buffer(b"abcd")
        self.calls["glMapBufferRange"] = Mock(return_value=C.addressof(storage))
        self.calls["glUnmapBuffer"] = Mock(return_value=1)
        self.call(0xCF, struct.pack("<IqqIQQQ", TARGET, offset, 4, 3, 0, 1, len(initial)) + initial
                  + struct.pack("<IQI", 0x0200003C, 0, 0)
                  + struct.pack("<IIQ4sQI", 0x02000311, TARGET, 4, b"1234", 0, 1))
        return storage.raw[:4]

    def test_readwrite_upload_patches_index_data_without_extra_readback(self):
        for initial in (b"abcd", b""):
            self.assertEqual(self.mapped(initial), b"1234")
            self.calls["glUnmapBuffer"].assert_called_once_with(TARGET)
            self.assertEqual(self.player.ctx.buffer_data[7][4:8], b"1234")
            self.assertNotIn(7, self.player.ctx.index_bounds)
            self.assertEqual(self.player.ssbo, [])

    def read_map(self, captured=b"", *, offset=8, token=1, unmap=0x02000311,
                 target=TARGET, upload=b"", status=1, live_status=1):
        storage = C.create_string_buffer(b"live")
        self.calls["glMapBufferRange"] = Mock(return_value=C.addressof(storage))
        self.calls["glUnmapBuffer"] = Mock(return_value=live_status)
        check = struct.pack("<IQI", 0x0200003C, 0, 0) if captured else b""
        self.call(0xCF, struct.pack("<IqqIQQQ", TARGET, offset, 4, 1, 0, token, len(captured))
                  + captured + bytes(-len(captured) % 4) + check
                  + struct.pack("<IIQ", unmap, target, len(upload)) + upload
                  + struct.pack("<QI", 0, status))

    def test_read_map_uses_live_output_for_vendor_and_mtk_packets(self):
        for captured, unmap in ((b"file", 0x02000311), (b"", 0x020000EE)):
            self.read_map(captured, unmap=unmap)
            self.calls["glMapBufferRange"].assert_called_once_with(TARGET, 8, 4, 1)
            self.calls["glUnmapBuffer"].assert_called_once_with(TARGET)
        self.assertTrue(self.player.mixed)
        self.assertEqual(self.player.ssbo, [b"live", b"live"])
        self.assertEqual(self.player.ctx.buffer_data[7], bytearray(128))

    def test_invalid_read_map_or_unmap_never_maps_live_buffer(self):
        for options in (dict(token=0), dict(offset=125), dict(captured=b"bad"),
                        dict(target=0x8892), dict(upload=b"data"), dict(status=0)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.read_map(**options)
            self.calls["glMapBufferRange"].assert_not_called()
        self.live[TARGET] = 82
        with self.assertRaisesRegex(ValueError, "mapping"):
            self.read_map()
        self.calls["glMapBufferRange"].assert_not_called()
        self.assertEqual(self.player.ssbo, [])

    def test_failed_live_unmap_discards_readback(self):
        with self.assertRaisesRegex(ValueError, "unmap failed"):
            self.read_map(live_status=0)
        self.assertEqual(self.player.ssbo, [])

    def test_changed_mapped_bytes_and_invalid_extents_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "input differs"):
            self.mapped(b"dcba")
        self.calls["glUnmapBuffer"].assert_called_once_with(TARGET)
        self.assertIn(7, self.player.ctx.index_bounds)
        with self.assertRaisesRegex(ValueError, "mapping"):
            self.mapped(offset=125)
        self.calls["glMapBufferRange"].assert_not_called()
