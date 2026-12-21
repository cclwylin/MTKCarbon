"""Rejected GLES output queries carry an error, not a returned array."""

import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import PTR, query_state_packet


def event(op, args, error):
    return struct.pack("<8I", 0x121, op, *args, *([0] * (4 - len(args))), 0x10A, error)


class RejectedOutputQueries(unittest.TestCase):
    def replay(self, packet, live):
        obj = Player.__new__(Player)
        obj.current = 1
        obj.s = Stream.__new__(Stream)
        obj.s.data, obj.s.pos = packet, 0
        self.driver = Mock()
        self.driver.glGetError.return_value = live
        obj.ctx = SimpleNamespace(context=1, queries={7: 13}, syncs={PTR: 29}, check=Mock(),
                                  fn=lambda name, *_: getattr(self.driver, name))
        obj.gl(obj.s.get() & 0xFFFFFF)
        self.assertEqual(obj.s.data[obj.s.pos:], struct.pack("<IQI", 0x0200003C, 0, live))
        self.driver.glGetError.assert_called_once_with()

    def test_queries_only_pass_local_objects_and_validate_actual_driver_errors(self):
        for probe, name, op, args, err, expected in (
            ("get_internalformativ", "glGetInternalformativ", 0xBA, (0x8D41, 0x8058, 0x9380, 0xFFFFFFFF),
             0x501, (0x8D41, 0x8058, 0x9380, -1)),
            ("get_queryiv", "glGetQueryiv", 0xBD, (0xFFFFFFFF, 0x8865), 0x500, (0xFFFFFFFF, 0x8865)),
            ("get_query_objectuiv", "glGetQueryObjectuiv", 0xBC, (7, 0x8867), 0x502, (13, 0x8867)),
            ("get_synciv", "glGetSynciv", 0xC1, (1, 0xFFFFFFFF, 32), 0x500, (29, 0xFFFFFFFF, 32)),
            ("get_synciv", "glGetSynciv", 0xC1, (0, 0x9112, 32), 0x501, (None, 0x9112, 32)),
        ):
            with self.subTest(probe=probe, args=args):
                log = event(op, args, err)
                packet, end = query_state_packet(log, 0, probe)
                self.assertEqual(end, len(log))
                self.replay(packet, err)
                self.assertEqual(getattr(self.driver, name).call_args.args[:len(expected)], expected)
                with self.assertRaisesRegex(ValueError, "error mismatch"):
                    self.replay(packet, 0)
                with self.assertRaises(ValueError):
                    self.replay(packet[:-1], err)
                self.assertFalse(self.driver.mock_calls)

    def test_invalid_event_never_becomes_a_query(self):
        probe = "get_synciv"
        log = event(0xC1, (1, 0x9112, 0xFFFFFFFF), 0x501)
        for bad in (log[:-1], log[:-8] + bytes(4) + log[-4:], log[:-4] + bytes(4),
                    event(0xC1, (2, 0x9112, 0xFFFFFFFF), 0x501),
                    event(0xC1, (1, 0xFFFFFFFF, 4096), 0x500),
                    event(0xBD, (0xFFFFFFFF, 0x8865), 0x500)):
            with self.assertRaises(ValueError):
                query_state_packet(bad, 0, probe)

    def test_unmapped_names_and_unbounded_output_are_rejected_before_dispatch(self):
        for probe, op, args, error in (
            ("get_query_objectuiv", 0xBC, (8, 0x8867), 0x502),
            ("get_synciv", 0xC1, (1, 0xFFFFFFFF, 32), 0x500),
            ("get_internalformativ", 0xBA, (0x8D41, 0x8058, 0xFFFFFFFF, 16), 0x500),
        ):
            packet, _ = query_state_packet(event(op, args, error), 0, probe)
            if op == 0xC1:
                packet = packet[:4] + struct.pack("<Q", 999) + packet[12:]
            if op == 0xBA:
                packet = packet[:16] + struct.pack("<I", 4096) + packet[20:]
            with self.assertRaises(ValueError):
                self.replay(packet, error)
            self.assertFalse(self.driver.mock_calls)
