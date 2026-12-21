"""Replay errors for glGetVertexAttrib* and glGetFragDataLocation."""

import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gles_play import Player, Stream
from gles_record import PTR, vertex_query_packet


def event(op, index, pname, limit, error):
    return struct.pack("<7I", 0x120, op, index, pname, limit, 0x10A, error)


class RejectedVertexQueries(unittest.TestCase):
    def replay(self, packet, error, limit=16, location=-1):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.player.s = stream = Stream.__new__(Stream)
        stream.data = packet
        stream.pos = 0
        self.driver = Mock()
        self.driver.glGetError.return_value = error
        self.driver.glGetFragDataLocation.return_value = location
        self.player.ctx = SimpleNamespace(context=1, objects={5: 80}, check=Mock(),
                                          binding=Mock(return_value=limit),
                                          fn=lambda name, *_: getattr(self.driver, name))
        self.player.gl(stream.get() & 0xFFFF)
        self.assertEqual(packet[stream.pos:], struct.pack("<IQI", 0x0200003C, 0, error))
        self.driver.glGetError.assert_called_once_with()

    def test_pointer_and_numeric_queries_have_an_output_token_but_no_data(self):
        for op, suffix in ((0x4D, "Pointerv"), (0x4E, "fv"), (0x4F, "iv"), (0xC6, "Iiv"), (0xC7, "Iuiv")):
            for index, pname, error in ((0, 0xFFFFFFFF, 0x500), (16, 0x8645 if op == 0x4D else 0x8622, 0x501)):
                with self.subTest(op=op, error=error):
                    packet, end = vertex_query_packet(event(op, index, pname, 16, error), 0)
                    self.assertEqual(end, 28)
                    self.assertEqual(packet[:32], struct.pack("<IIIQQI", 0x02000000 | op, index, pname,
                                                               PTR, 1, error))
                    self.replay(packet, error)
                    args = getattr(self.driver, "glGetVertexAttrib" + suffix).call_args.args
                    self.assertEqual(args[:2], (index, pname))
                    self.assertNotEqual(args[2], PTR)

    def test_require_matching_limit_pointer_error_and_driver(self):
        packet, _ = vertex_query_packet(event(0x4E, 16, 0x8622, 16, 0x501), 0)
        for bad, error, limit in ((packet, 0x501, 17), (packet, 0x500, 16), (packet[:-1], 0x501, 16),
                                  (packet[:12] + bytes(8) + packet[20:], 0x501, 16)):
            with self.assertRaises(ValueError):
                self.replay(bad, error, limit)

    def test_invalid_frag_location_checks_driver_result_and_error(self):
        packet, _ = vertex_query_packet(event(0xB6, 5, 0xFFFFFFFF, 0, 0x502), 0)
        self.replay(packet, 0x502)
        program, name = self.driver.glGetFragDataLocation.call_args.args
        self.assertEqual((program, name.value), (80, b"gl_FragColor"))
        for data, error, result in ((packet, 0x502, 0), (packet, 0, -1),
                                    (packet.replace(b"Color", b"Wrong"), 0x502, -1),
                                    (packet[:-4], 0x502, -1)):
            with self.assertRaises(ValueError):
                self.replay(data, error, location=result)

    def test_reject_unverified_events(self):
        good = event(0x4D, 16, 0x8645, 16, 0x501)
        for invalid in (good[:-1], good[:20] + bytes(4) + good[24:], event(0x4D, 15, 0x8645, 16, 0x501),
                        event(0xC7, 16, 0x8645, 16, 0x501), event(0xB6, 5, 0, 0, 0x502),
                        event(0x4E, 0, 0xFFFFFFFF, 16, 0x501), event(0x4E, 0, 0xFFFFFFFF, 0, 0x500)):
            with self.assertRaises(ValueError):
                vertex_query_packet(invalid, 0)
