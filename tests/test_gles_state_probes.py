"""The driver's error and the recorded application error must agree."""

import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_coverage import cross_environment
from gles_play import Player, Stream
from gles_record import PTR
from gles_state import STATE_CALLS, state_probe_packet


def packet(op, a, b, limit, error):
    log = struct.pack("<7I", 0x11C, op, a, b, limit, 0x10A, error)
    encoded, end = state_probe_packet(log, 0, STATE_CALLS[op][0], PTR)
    assert end == len(log)
    return encoded


def play(data, error, limit=0, prefix=b"", result=None):
    player = Player.__new__(Player)
    player.current = 1
    player.s = Stream.__new__(Stream)
    player.s.data = prefix + data
    player.s.pos = len(prefix)
    invoke = Mock(return_value=result)
    player.ctx = SimpleNamespace(context=1, check=Mock(), binding=lambda key: limit,
                                 fn=lambda name, *_: (lambda: error) if name == "glGetError" else invoke)
    player.gl(player.s.get() & 0xFFFFFF)
    return player.s.data[player.s.pos:], invoke


class StateProbeTests(unittest.TestCase):
    def test_negative_getters_have_no_output_payload(self):
        bad = 0xFFFFFFFF
        for op, a, b, limit, error in (
            (0x3A, bad, 0, 0, 0x500), (0x3D, bad, 0, 0, 0x500), (0x3F, bad, 0, 0, 0x500),
            (0xB8, bad, 0, 0, 0x500), (0xB7, 0x90D5, 80, 80, 0x501),
            (0xB9, 0x8A28, 90, 90, 0x501), (0x102, 0x8A28, 90, 90, 0x501),
            (0x3B, bad, 0x8764, 0, 0x500), (0xB4, 0x8892, 0x8764, 0, 0x502),
            (0x30F, 0x8892, 0x88BD, 0, 0x502), (0x42, 0x8D41, 0x8D42, 0, 0x502),
            (0x48, bad, 0x2800, 0, 0x500), (0x49, 0xDE1, bad, 0, 0x500),
            (0x215, bad, bad, 0, 0x500), (0x216, bad, bad, 0, 0x500),
        ):
            with self.subTest(op=op):
                data = packet(op, a, b, limit, error)
                self.assertEqual(data[-36:], struct.pack("<QQIIQI", PTR, 1, error, 0x0200003C, 0, error))
                rest, driver = play(data, error, limit)
                self.assertEqual(rest, data[-16:])
                self.assertNotEqual(driver.call_args.args[-1], PTR)
                with self.assertRaises(ValueError):
                    play(data, 0, limit)
                with self.assertRaises(ValueError):
                    play(data[:-36] + bytes(8) + data[-28:], error, limit)
                if error != 0x500:
                    with self.assertRaises(ValueError):
                        play(data, error, limit + 1)

    def test_capabilities_and_return_values(self):
        bad = 0xFFFFFFFF
        for op, a, b, error in ((42, bad, 0, 0x500), (38, bad, 0, 0x500),
                                 (0x50, 0x8192, bad, 0x500), (0x47, bad, 0, 0x500),
                                 (0x52, 4, 0, 0x500), (0x144, bad, bad, 0x500),
                                 (0x148, 0xBE2, bad, 0x501), (0x156, bad, 1, 0x500)):
            data = packet(op, a, b, 0, error)
            rest, _ = play(data, error)
            self.assertEqual(rest, data[-16:])
            with self.assertRaises(ValueError):
                play(data[:-1], error)
            if op in (0x47, 0x52, 0x156):
                with self.assertRaises(ValueError):
                    play(data, error, result=1)
                with self.assertRaises(ValueError):
                    play(data[:-20] + struct.pack("<I", 1) + data[-16:], error)

    def test_extension_boundary_requires_matching_count(self):
        data = packet(0xC0, 0x1F03, 153, 153, 0x501)
        query = struct.pack("<IIQQQI", 0x0200003F, 0x821D, PTR, 0, 1, 153)
        rest, driver = play(data, 0x501, 154, query)
        driver.assert_called_once_with(0x1F03, 154)
        self.assertEqual(rest, data[-16:])
        for bad in (b"", query[:-4] + struct.pack("<I", 152), query + bytes(4)):
            with self.assertRaises(ValueError):
                play(data, 0x501, 154, bad)

    def test_reject_mismatched_events(self):
        valid = struct.pack("<7I", 0x11C, 42, 0xFFFFFFFF, 0, 0, 0x10A, 0x500)
        for pos, value in ((0, 0), (4, 38), (8, 0x8D69), (12, 1), (20, 0), (24, 0x502)):
            altered = bytearray(valid)
            struct.pack_into("<I", altered, pos, value)
            with self.assertRaises(ValueError):
                state_probe_packet(altered, 0, "enable", PTR)
        with self.assertRaises(ValueError):
            state_probe_packet(valid[:-1], 0, "enable", PTR)

    def test_state_scope_and_native_shader_extensions(self):
        for method in ("callbacks", "log", "get_error"):
            prefix = f"dEQP-GLES31.functional.debug.negative_coverage.{method}."
            for operation in ("get_uniformfv", "get_active_attrib", "get_nuniformiv"):
                env = cross_environment(prefix + "state." + operation)
                self.assertEqual(env["MTK_GLES_STATE_PROBE"], operation)
                self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
            self.assertNotIn("MTK_GLES_STATE_PROBE", cross_environment(prefix + "shader.link_program"))
