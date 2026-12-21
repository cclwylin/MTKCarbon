"""Check genuine shader errors against both Carbon error records and the live context."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Player, Stream
from gles_coverage import cross_environment
from gles_record import shader_error_packet


def words(*xs):
    return struct.pack(f"<{len(xs)}I", *xs)


class RejectedShaderTests(unittest.TestCase):
    def prepare(self, payload, error, *, live=None, query=None, active=False):
        player = Player.__new__(Player)
        player.current = 1
        packet = payload + (words(0x0200003C, 0, 0, error) if query is None else query)
        with patch("gles_play._read", return_value=([packet], {})):
            player.s = Stream("in-memory")
        functions = {
            "glIsProgram": lambda obj: obj == 20,
            "glIsShader": lambda obj: obj == 10,
            "glGetError": Mock(return_value=error if live is None else live),
        }
        call = Mock(return_value=0)
        player.ctx = SimpleNamespace(
            context=1, objects={1: 10, 2: 20, 3: 30}, program_shaders={20: {10}}, bound_program=2,
            check=Mock(), fn=lambda name, *args: functions.get(name, call),
            binding=lambda pname: active and pname == 0x8E24,
        )
        return player, call

    def test_bad_stage_requires_zero_name_and_both_error_records(self):
        data = words(0xFFFFFFFF, 1, 0, 0x500, 0)
        p, call = self.prepare(data, 0x500)
        p.gl(26)
        call.assert_called_once_with(0xFFFFFFFF)
        self.assertEqual(p.ctx.objects, {1: 10, 2: 20, 3: 30})
        self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, 0x500))
        for bad, query in ((data, b""), (data, words(0x0200003C, 0, 0, 0x501)),
                           (data[:-4] + words(1), None), (words(0x8B30) + data[4:], None)):
            p, call = self.prepare(bad, 0x500, query=query)
            with self.assertRaises(ValueError):
                p.gl(26)
            call.assert_not_called()
        for live, result in ((0, 0), (0x500, 8)):
            p, call = self.prepare(data, 0x500, live=live)
            call.return_value = result
            with self.assertRaises(ValueError):
                p.gl(26)

    def test_deleted_names_wrong_types_and_duplicate_attachment(self):
        for op, params, error, actual in (
            (20, (3,), 0x501, (30,)), (20, (2,), 0x502, (20,)),
            (30, (1,), 0x502, (10,)), (32, (3,), 0x501, (30,)),
            (1, (2, 1), 0x502, (20, 10)), (37, (2, 3), 0x501, (20, 30)),
            (89, (1,), 0x502, (10,)), (130, (3,), 0x501, (30,)), (131, (1,), 0x502, (10,)),
            (98, (1, 0xFFFFFFFF, 0, 0, 0, 0), 0x501, (10, -1, None, None)),
            (98, (2, 0, 0, 0, 0, 0), 0x502, (20, 0, None, None)),
            (0xD2, (2, 0x8257, 2), 0x501, (20, 0x8257, 2)),
        ):
            with self.subTest(op=op, params=params):
                p, call = self.prepare(words(*params, 1, 0, error), error)
                p.gl(op)
                call.assert_called_once_with(*actual)
                self.assertEqual(p.ctx.program_shaders, {20: {10}})
                self.assertEqual(p.ctx.bound_program, 2)

    def test_invalid_binary_uses_one_local_shader_and_no_binary_data(self):
        p, call = self.prepare(words(1, 77, 0, 1, 0, 1, 0xFFFFFFFF, 0, 0, 0, 1, 0, 0x500), 0x500)
        p.gl(97)
        count, shaders, fmt, data, length = call.call_args.args
        self.assertEqual((count, list(shaders), fmt, data, length), (1, [10], 0xFFFFFFFF, None, 0))

    def test_rejected_program_change_requires_active_feedback(self):
        for op in (89, 130):
            p, call = self.prepare(words(2, 1, 0, 0x502), 0x502)
            with self.assertRaises(ValueError):
                p.gl(op)
            call.assert_not_called()
            p, call = self.prepare(words(2, 1, 0, 0x502), 0x502, active=True)
            p.gl(op)
            call.assert_called_once_with(20)

    def test_locations_separate_error_from_inactive_return(self):
        for op in (0x39, 0x4A):
            for error in (0x501, 0x502):
                packet = shader_error_packet(op, 2, 0xFFFFFFFF, 0, error)
                self.assertEqual(packet[-20:], words(0xFFFFFFFF, 0x0200003C, 0, 0, error))
                for recorded, live, result in ((error, error, -1), (0, error, -1),
                                               (error, 0, -1), (error, error, 0)):
                    p, call = self.prepare(packet[4:-16], recorded, live=live)
                    call.return_value = result
                    if recorded == live == error and result == -1:
                        p.gl(op)
                        self.assertEqual(call.call_args.args[0], 20)
                        self.assertEqual(call.call_args.args[1].value, b"test")
                        self.assertEqual(p.s.get("IQI"), (0x0200003C, 0, error))
                    else:
                        with self.assertRaises(ValueError):
                            p.gl(op)

    def test_probe_is_limited_to_specific_negative_cases(self):
        prefix = "dEQP-GLES31.functional.debug.negative_coverage."
        for mode in ("callbacks", "log", "get_error"):
            env = cross_environment(prefix + mode + ".shader.create_shader")
            self.assertEqual(env["MTK_GLES_SHADER_PROBE"], "1")
        for other in ("callbacks.buffer.create_shader", "callbacks.shader.create_shader_extra"):
            self.assertNotIn("MTK_GLES_SHADER_PROBE", cross_environment(prefix + other))
