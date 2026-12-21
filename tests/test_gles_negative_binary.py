"""Negative program binaries must retain the queried GL error and use only a live export."""
import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream
from gles_record import PTR, encode, shader_error_packet


class BinaryProbeTests(unittest.TestCase):
    def setUp(self):
        self.binary = b"\x00abc\xff"
        self.error = 0x502
        self.export, self.load = Mock(), Mock()

        def info(program, query, out):
            linked = int(program == 31)
            value = {0x8B82: linked, 0x8741: linked * len(self.binary)}[query]
            C.cast(out, C.POINTER(C.c_int))[0] = value

        calls = dict(glIsProgram=lambda p: p in (31, 32), glIsShader=lambda p: p == 33,
                     glGetProgramiv=info, glGetError=lambda: self.error,
                     glGetProgramBinary=self.export, glProgramBinary=self.load)
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.player.ctx = SimpleNamespace(
            context=1, objects={1: 31, 2: 32, 3: 33}, program_binary=(31, 0x875F, self.binary),
            fn=lambda name, *_: calls[name], check=Mock())

    def replay(self, packet):
        with patch("gles_play._read", return_value=([packet], {})):
            stream = self.player.s = Stream("in-memory")
        self.player.gl(stream.get() & 0xFFFFFF)
        self.assertEqual(stream.take(16), struct.pack("<IQI", 0x0200003C, 0, self.error))
        self.assertFalse(stream.ready())

    def test_rejected_exports_have_no_output_fields(self):
        for key, size in ((1, 0), (1, 4), (2, 0)):
            packet = shader_error_packet(0xBB, key, size, 0, 0x502)
            self.assertEqual(packet[:48], struct.pack("<III4QI", 0x020000BB, key, size, PTR, PTR, PTR, 1, 0x502))
            self.replay(packet)
            self.assertEqual(self.export.call_args.args[:2], (30 + key, size))
        self.assertEqual(self.export.call_count, 3)

    def test_require_undersized_capacity_and_the_same_driver_error(self):
        error = shader_error_packet(0xBB, 1, 4, 0, 0x502)
        for packet in (error[:-16], error[:-1] + b"\x01", shader_error_packet(0xBB, 1, 5, 0, 0x502),
                       shader_error_packet(0xBB, 2, 4, 0, 0x502)):
            with self.assertRaises(ValueError):
                self.replay(packet)
        self.export.assert_not_called()
        self.error = 0
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.replay(error)

    def test_rejected_import_uses_local_bytes_and_does_not_change_program(self):
        local = self.player.ctx.program_binary
        for key, fmt, self.error in ((3, 0x875F, 0x502), (2, 0xFFFFFFFF, 0x500)):
            packet = shader_error_packet(0xD1, key, fmt, 5, self.error, self.binary)
            self.replay(packet)
            self.load.assert_called_with(30 + key, fmt, self.binary, 5)
            self.assertIs(self.load.call_args.args[2], self.binary)
            self.assertIs(self.player.ctx.program_binary, local)
        for key, fmt, error, data in ((2, 0x875F, 0x502, self.binary), (3, 0xFFFFFFFF, 0x500, self.binary),
                                      (3, 0x875F, 0x502, b"other")):
            with self.assertRaises(ValueError):
                self.replay(shader_error_packet(0xD1, key, fmt, 5, error, data))
        self.assertEqual(self.load.call_count, 2)

    def test_recorder_requires_a_matching_export_and_immediate_error(self):
        body = struct.pack("<III4QIIQ", 0x020000BB, 1, 5, PTR, PTR, PTR, 0, 5, 0x875F, 5)
        body += self.binary + bytes(3)
        export = struct.pack("<II", 0x102, len(body)) + body
        rejected = struct.pack("<7I", 0x112, 0xD1, 3, 0x875F, 5, 0x10A, 0x502)
        for data in (rejected, export + rejected[:-8], export + rejected[:-4] + bytes(4),
                     export + rejected[:16] + struct.pack("<I", 4) + rejected[20:]):
            with self.assertRaisesRegex(ValueError, "shader probe"):
                encode(data, 1, shader_probe=True)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(export + rejected, 1, shader_probe=True)
