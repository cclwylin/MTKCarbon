"""Check the binding probes against the wire layout and the replay context."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_coverage import cross_environment
from gles_play import Player, Stream
from gles_record import PTR, encode, shader_error_packet


BAD = 0xFFFFFFFF


def binding_packet(op, key, index, arg, error):
    if op == 2:
        data = struct.pack("<IIQQ", key, index, PTR, len(arg)) + arg + bytes(-len(arg) & 3)
    else:
        data = struct.pack("<III", key, index, arg)
    tail = struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error) if error else bytes(8)
    return struct.pack("<I", 0x02000000 | op) + data + tail


class NegativeBindingTests(unittest.TestCase):
    def setUp(self):
        self.attrib, self.block = Mock(), Mock()
        self.error = Mock(return_value=0)

        def info(program, param, out):
            self.assertEqual(program, 31)
            C.cast(out, C.POINTER(C.c_int))[0] = {0x8A36: 1, 0x8B86: 4}[param]

        calls = dict(glIsProgram=lambda p: p == 31, glIsShader=lambda p: p == 32,
                     glGetProgramiv=info, glGetError=self.error,
                     glBindAttribLocation=self.attrib, glUniformBlockBinding=self.block)
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.player.ctx = SimpleNamespace(
            context=1, objects={1: 31, 2: 32}, check=Mock(),
            binding=lambda pname: {0x8869: 16, 0x8A2F: 90}[pname], fn=lambda name, *_: calls[name])

    def replay(self, packet, error):
        self.error.return_value = error
        with patch("gles_play._read", return_value=([packet], {})):
            stream = self.player.s = Stream("in-memory")
        self.player.gl(stream.get() & 0xFFFFFF)
        if error:
            self.assertEqual(stream.get("IQI"), (0x0200003C, 0, error))
        self.assertFalse(stream.ready())
        self.assertEqual(self.player.ctx.objects, {1: 31, 2: 32})

    def test_attribute_errors_preserve_name_and_translate_live_objects(self):
        for key, index, name, error in ((1, 16, b"test", 0x501), (1, 15, b"gl_test", 0x502),
                                        (BAD, 15, b"test", 0x501), (2, 15, b"test", 0x502)):
            packet = shader_error_packet(2, key, index, int(name == b"gl_test"), error)
            self.assertEqual(packet, binding_packet(2, key, index, name, error))
            self.replay(packet, error)
            obj, slot, text = self.attrib.call_args.args
            self.assertEqual((slot, text.value), (index, name))
            if key == BAD:
                self.assertNotIn(obj, (0, 31, 32, BAD))
            else:
                self.assertEqual(obj, self.player.ctx.objects[key])
        self.assertEqual(self.attrib.call_count, 4)

    def test_block_errors_check_program_type_and_limits(self):
        for key, index, error in ((1, BAD, 0x501), (1, 5, 0x501), (1, 90, 0x501),
                                  (BAD, 0, 0x501), (2, 0, 0x502)):
            packet = shader_error_packet(0xE7, key, index, 0, error)
            self.assertEqual(packet, binding_packet(0xE7, key, index, 0, error))
            self.replay(packet, error)
            obj, slot, binding = self.block.call_args.args
            self.assertEqual((slot, binding), (index, 0))
            if key == BAD:
                self.assertNotIn(obj, (0, 31, 32, BAD))
            else:
                self.assertEqual(obj, self.player.ctx.objects[key])
        self.assertEqual(self.block.call_count, 5)

    def test_malformed_queries_and_valid_bindings_cannot_claim_errors(self):
        for packet in (binding_packet(2, 1, 16, b"test", 0x501), binding_packet(0xE7, 1, 5, 0, 0x501)):
            for malformed in (packet[:-16], packet[:-4] + bytes(4), packet[:-20] + bytes(4) + packet[-16:],
                              packet[:-28] + struct.pack("<Q", 2) + packet[-20:]):
                with self.assertRaises(ValueError):
                    self.replay(malformed, 0x501)
        for args in ((2, 1, 15, b"test", 0x501), (2, 1, 15, b"gl_test", 0x501),
                     (2, 1, 16, b"test\0extra", 0x501), (2, 3, 15, b"test", 0x501),
                     (0xE7, 1, 5, 1, 0x501), (0xE7, 1, 0, 0, 0x501), (0xE7, 2, 0, 0, 0x501)):
            with self.assertRaises(ValueError):
                self.replay(binding_packet(*args), 0x501)
        self.attrib.assert_not_called()
        self.block.assert_not_called()

    def test_probe_inputs_checked_against_local_limits(self):
        self.player.ctx.binding = {0x8869: 32, 0x8A2F: 100}.__getitem__
        for args in ((2, 1, 16, b"test", 0x501), (0xE7, 1, 90, 0, 0x501)):
            with self.assertRaises(ValueError):
                self.replay(binding_packet(*args), 0x501)
        self.attrib.assert_not_called()
        self.block.assert_not_called()
        self.replay(binding_packet(2, 1, 32, b"test", 0x501), 0x501)
        self.replay(binding_packet(0xE7, 1, 100, 0, 0x501), 0x501)

    def test_recorded_error_must_match_driver(self):
        for packet in (binding_packet(2, 1, 16, b"test", 0x501), binding_packet(0xE7, 1, 5, 0, 0x501)):
            with self.assertRaises(ValueError):
                self.replay(packet, 0)
        self.attrib.assert_called_once()
        self.block.assert_called_once()

    def test_recorder_rejects_unexpected_parameters(self):
        for args in ((2, 1, 16, 2, 0x501), (2, 1, 15, 0, 0x500), (2, 1, 15, 1, 0x501),
                     (0xE7, 1, 5, 1, 0x501), (0xE7, 1, 5, 0, 0x500), (0xE7, 1, 5, 0, 0x502)):
            with self.assertRaises(ValueError):
                shader_error_packet(*args)

    def test_only_exact_negative_cases_request_probe_and_no_frames_are_added(self):
        prefix = "dEQP-GLES31.functional.debug.negative_coverage."
        for mode in ("callbacks", "log", "get_error"):
            for leaf in ("bind_attrib_location", "uniform_block_binding"):
                case = prefix + mode + ".shader." + leaf
                self.assertEqual(cross_environment(case)["MTK_GLES_SHADER_PROBE"], "1")
                self.assertNotIn("MTK_GLES_SHADER_PROBE", cross_environment(case + "_extra"))
        events = struct.pack("<7I", 0x112, 2, 1, 16, 0, 0x10A, 0x501)
        events += struct.pack("<7I", 0x112, 0xE7, 1, 5, 0, 0x10A, 0x501)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(events, 1, shader_probe=True)

    def test_successful_bindings_do_not_require_error_queries(self):
        self.replay(binding_packet(2, 1, 0, b"position", 0), 0)
        obj, index, name = self.attrib.call_args.args
        self.assertEqual((obj, index, name.value), (31, 0, b"position"))
        self.replay(binding_packet(0xE7, 1, 0, 3, 0), 0)
        self.block.assert_called_once_with(31, 0, 3)
        self.error.assert_not_called()
