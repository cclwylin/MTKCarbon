"""Debug output replay uses only process-local pointers and checks query results."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


class DebugStateTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.calls = {name: Mock() for name in (
            "glPushDebugGroup", "glPopDebugGroup", "glGetIntegerv", "glDebugMessageCallback",
            "glGetPointerv", "glBindBuffer", "glGetError", "glGenBuffers", "glDeleteBuffers"
        )}
        self.player.ctx = SimpleNamespace(
            context=1, check=Mock(), buffers={}, debug_tokens=(0, 0),
            fn=lambda name, *_: self.calls[name],
        )

    def dispatch(self, op, data):
        s = self.player.s = Stream.__new__(Stream)
        s.data = data + struct.pack("<I", 0x0200002C)
        s.pos = 0
        self.player.gl(op)
        self.assertEqual(s.get(), 0x0200002C)

    def test_push_label_depth_and_pop(self):
        label = struct.pack("<IIiQQ", 0x824A, 1, -1, 100, 3) + b"abc\0" + bytes(8)
        self.dispatch(0x247, label)
        self.assertEqual(self.calls["glPushDebugGroup"].call_args.args[3].value, b"abc")
        for n in (-2, 4):
            with self.assertRaisesRegex(ValueError, "debug group label"):
                self.dispatch(0x247, label[:8] + struct.pack("<i", n) + label[12:])
        self.calls["glPushDebugGroup"].assert_called_once()

        def read_depth(pname, ptr):
            C.cast(ptr, C.POINTER(C.c_int))[0] = 2

        self.calls["glGetIntegerv"].side_effect = read_depth
        self.dispatch(63, struct.pack("<IQQQI", 0x826D, 1, 0, 1, 2))
        with self.assertRaisesRegex(ValueError, "depth differs"):
            self.dispatch(63, struct.pack("<IQQQI", 0x826D, 1, 0, 1, 1))
        self.dispatch(0x246, bytes(8))
        self.calls["glPopDebugGroup"].assert_called_once_with()

    def test_callback_identity_and_clear(self):
        def query(pname, ptr):
            args = self.calls["glDebugMessageCallback"].call_args.args
            C.cast(ptr, C.POINTER(C.c_void_p))[0] = C.cast(args[pname - 0x8244], C.c_void_p).value

        self.calls["glGetPointerv"].side_effect = query
        self.dispatch(0x23D, struct.pack("<QQQ", 101, 202, 0))
        for i, arg in enumerate(self.calls["glDebugMessageCallback"].call_args.args):
            self.assertNotIn(C.cast(arg, C.c_void_p).value, (None, 101, 202))
            self.dispatch(0x243, struct.pack("<IQQQ", 0x8244 + i, 1, 0, 101 * (i + 1)))
        with self.assertRaisesRegex(ValueError, "token differs"):
            self.dispatch(0x243, struct.pack("<IQQQ", 0x8244, 1, 0, 202))
        self.dispatch(0x23D, bytes(24))
        self.calls["glDebugMessageCallback"].assert_called_with(None, None)
        self.dispatch(0x243, struct.pack("<IQQQ", 0x8244, 1, 0, 0))

    def test_invalid_buffer_parameters_require_real_driver_error(self):
        for op in (3, 28, 49):
            args = struct.pack("<II" if op == 3 else "<IQ", 0xFFFFFFFF, 0)
            error = 0x500 if op == 3 else 0x501
            packet = args + struct.pack("<QI", 1, error)
            self.calls["glGetError"].return_value = error
            self.dispatch(op, packet)
            self.calls["glGetError"].return_value = 0
            with self.assertRaisesRegex(ValueError, "error mismatch"):
                self.dispatch(op, packet)

    def test_negative_draw_count_uses_null_and_preserves_error(self):
        self.calls["glDrawBuffers"] = Mock()
        self.calls["glGetError"].return_value = 0x501
        data = struct.pack("<iQQI", -1, 0, 1, 0x501)
        self.dispatch(0xA5, data)
        self.calls["glDrawBuffers"].assert_called_once_with(-1, None)
        with self.assertRaisesRegex(ValueError, "count error"):
            self.dispatch(0xA5, struct.pack("<iQQI", -1, 0, 1, 0x500))
        with self.assertRaisesRegex(ValueError, "draw buffer count"):
            self.dispatch(0xA5, struct.pack("<iQQ", -1, 0, 0))
        self.calls["glDrawBuffers"].assert_called_once()

    def test_debug_queue_count_and_length_must_match_live_values(self):
        self.player.ctx.binding = {0x9145: 2, 0x8243: 40}.__getitem__
        for pname, value in ((0x9145, 2), (0x8243, 40)):
            self.dispatch(63, struct.pack("<IQQQi", pname, 1, 0, 1, value))
            with self.assertRaisesRegex(ValueError, "debug queue differs"):
                self.dispatch(63, struct.pack("<IQQQi", pname, 1, 0, 1, value - 1))
            with self.assertRaisesRegex(ValueError, "invalid debug queue query"):
                self.dispatch(63, struct.pack("<IQQQi", pname, 1, 0, 2, value))

    def test_debug_log_text_and_metadata_are_checked(self):
        values = (0x8246, 0x824C, 1, 0x9146, 4)
        packet = struct.pack("<Ii7QI", 1, 4, 1, 2, 3, 4, 5, 6, 0, 1)
        packet += b"".join(struct.pack("<QI", 1, v) for v in values)
        packet += struct.pack("<Q", 4) + b"msg\0"

        def query(n, size, *ptrs):
            self.assertEqual((n, size), (1, 4))
            for pointer, value in zip(ptrs[:5], values, strict=True):
                C.cast(pointer, C.POINTER(C.c_uint))[0] = value
            ptrs[-1].raw = b"msg\0"
            return 1

        self.calls["glGetDebugMessageLog"] = query
        self.dispatch(0x240, packet)
        with self.assertRaisesRegex(ValueError, "debug log differs"):
            self.dispatch(0x240, packet[:-4] + b"bad\0")
