"""Rejected direct draws must have a matching driver error and no vertex fetches."""
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


def failed(command, error):
    return command + struct.pack("<QQIIQI", 0, 1, error, 0x0200003C, 0, error)


def indices(count=1, kind=0x1401, data=b"\0"):
    return struct.pack("<iIQQ", count, kind, 0x12345, len(data)) + data + bytes(-len(data) % 4)


class NegativeVertexDrawTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.player = Player.__new__(Player)
        self.ctx = self.player.ctx = SimpleNamespace(
            enabled=set(), vao=0, bindings={}, check=Mock(), binding=Mock(return_value=0),
            objects={3: 11}, bound_program=3, fn=lambda name, *_: getattr(self.driver, name))

    def replay(self, op, data, actual):
        self.driver.glGetError.return_value = actual
        s = self.player.s = Stream.__new__(Stream)
        s.pos, s.data = 0, data
        self.player.draw(op)
        self.assertEqual((s.pos, s.get()), (len(data) - 16, 0x0200003C))

    def test_array_enum_and_signed_counts(self):
        self.replay(40, failed(struct.pack("<III", 0xFFFFFFFF, 0, 1), 0x500), 0x500)
        self.driver.glDrawArrays.assert_called_once_with(0xFFFFFFFF, 0, 1)
        for n, instances in ((-1, 1), (1, -1)):
            self.replay(0xA4, failed(struct.pack("<IIii", 4, 0, n, instances), 0x501), 0x501)
            self.driver.glDrawArraysInstanced.assert_called_with(4, 0, n, instances)

    def test_indexed_negative_counts_use_local_zeroed_storage(self):
        command = bytes(4) + indices(-1, data=b"")
        self.replay(41, failed(command, 0x501), 0x501)
        args = self.driver.glDrawElements.call_args.args
        self.assertEqual(args[:3], (0, -1, 0x1401))
        self.assertEqual(args[3][0], 0)
        command = bytes(4) + indices(11, data=b"\0" + b"x" * 10) + struct.pack("<ii", -1, 1)
        self.replay(0x30A, failed(command, 0x501), 0x501)
        args = self.driver.glDrawElementsInstancedBaseVertexOES.call_args.args
        self.assertEqual(args[:3] + args[4:], (0, 11, 0x1401, -1, 1))
        self.assertEqual(bytes(args[3]), bytes(len(bytes(args[3]))))

    def test_inverted_range_only_in_rejected_packet(self):
        command = struct.pack("<III", 0, 1, 0) + indices()
        self.replay(0xA7, failed(command, 0x501), 0x501)
        self.assertEqual(self.driver.glDrawRangeElements.call_args.args[:5], (0, 1, 0, 1, 0x1401))
        with self.assertRaises(ValueError):
            self.replay(0xA7, command + bytes(16), 0)
        self.driver.glDrawRangeElements.assert_called_once()

    def test_incomplete_framebuffer_needs_live_status_and_error(self):
        data = failed(bytes(4) + indices(), 0x506)
        self.driver.glCheckFramebufferStatus.return_value = 0x8CD5
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.replay(41, data, 0x506)
        self.driver.glDrawElements.assert_not_called()
        self.driver.glCheckFramebufferStatus.return_value = 0x8CD7
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.replay(41, data, 0)
        self.replay(41, data, 0x506)

    def test_geometry_draw_requires_live_mismatch(self):
        command = struct.pack("<I", 4) + indices(kind=0x1405, data=bytes(4)) + struct.pack("<i", 1)
        data = failed(command, 0x502)
        self.driver.glGetProgramiv.side_effect = lambda *a: setattr(a[-1]._obj, "value", primitive)
        primitive = 4
        with self.assertRaisesRegex(ValueError, "primitive mismatch"):
            self.replay(0x309, data, 0x502)
        self.driver.glDrawElementsBaseVertexOES.assert_not_called()
        primitive = 0
        self.replay(0x309, data, 0x502)
        self.driver.glDrawElementsBaseVertexOES.assert_called_once()

    def test_bad_shapes_state_and_error_queries_do_not_draw(self):
        command = bytes(4) + indices(kind=0x1406)
        data = failed(command, 0x500)
        for payload in (data[:-16], data[:-4] + bytes(4), failed(command, 0x501),
                        failed(bytes(4) + indices(-1, 0x1406, b""), 0x500),
                        failed(bytes(4) + indices(kind=0x1406, data=b"\1"), 0x500),
                        failed(bytes(4) + indices(kind=0x1406, data=bytes(4)), 0x500)):
            with self.assertRaises(ValueError):
                self.replay(41, payload, 0x500)
        self.ctx.binding.side_effect = lambda key: int(key == 0x8895)
        with self.assertRaises(ValueError):
            self.replay(41, data, 0x500)
        self.ctx.binding.side_effect = None
        self.ctx.enabled.add(1)
        with self.assertRaises(ValueError):
            self.replay(41, data, 0x500)
        self.driver.glDrawElements.assert_not_called()
