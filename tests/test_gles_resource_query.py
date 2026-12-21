"""Check GLES program resource results against live values, including small buffers."""
import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


def blob(data):
    return struct.pack("<Q", len(data)) + data + bytes(-len(data) % 4)


class ResourceQueries(unittest.TestCase):
    def setUp(self):
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.fn = Mock()
        self.p.ctx = SimpleNamespace(context=1, objects={3: 57}, check=Mock(),
                                     fn=Mock(return_value=self.fn))
        self.s = self.p.s = Stream.__new__(Stream)

    def query(self, op, payload):
        self.s.pos = 0
        self.s.data = struct.pack("<II", 3, 0x92E1) + payload + struct.pack("<I", 0x0200003C)
        self.p.gl(op)
        self.assertEqual(self.s.get(), 0x0200003C)

    def test_signed_location_and_unsigned_index(self):
        packet = struct.pack("<Q", 1) + blob(b"u.x") + struct.pack("<Qi", 0, -1)
        self.fn.return_value = -1
        self.query(0x109, packet)
        self.assertEqual(self.fn.call_args.args[:2], (57, 0x92E1))
        self.assertEqual(self.fn.call_args.args[2].value, b"u.x")
        self.fn.return_value = 0xFFFFFFFF
        self.query(0x108, packet)
        self.fn.return_value = 1
        with self.assertRaisesRegex(ValueError, "result differs"):
            self.query(0x109, packet)
        with self.assertRaisesRegex(ValueError, "invalid resource lookup"):
            self.query(0x108, packet.replace(b"u.x", b"u\x00x"))

    def test_short_name_and_untouched_zero_sized_buffer(self):
        def query(key, interface, index, capacity, length, out):
            if capacity:
                out.value = b"ab"
            if length:
                length._obj.value = 2 if capacity else 0

        self.fn.side_effect = query
        header = struct.pack("<IiQQQ", 5, 3, 1, 1, 0)
        self.query(0x10A, header + struct.pack("<Qi", 1, 2) + blob(b"ab"))
        with self.assertRaisesRegex(ValueError, "name differs"):
            self.query(0x10A, header + struct.pack("<Qi", 1, 2) + blob(b"ac"))
        with self.assertRaisesRegex(ValueError, "length differs"):
            self.query(0x10A, header + struct.pack("<Qi", 1, 1) + blob(b"ab"))
        self.query(0x10A, struct.pack("<IiQQQ", 5, 0, 0, 1, 0) + blob(b"stale"))

    def test_only_written_properties_are_results(self):
        def query(key, interface, index, count, props, capacity, length, out):
            if length:
                length._obj.value = 1
            out[0] = 13

        self.fn.side_effect = query
        header = struct.pack("<IiQQIiQQQ", 5, 1, 1, 1, 0x92F9, 2, 0, 1, 0)
        self.query(0x10B, header + struct.pack("<Qii", 2, 13, 99))
        self.assertIsNone(self.fn.call_args.args[-2])
        with self.assertRaisesRegex(ValueError, "parameters differ"):
            self.query(0x10B, header + struct.pack("<Qii", 2, 17, 99))
        with self.assertRaisesRegex(ValueError, "parameter extent"):
            self.query(0x10B, header + struct.pack("<Qi", 1, 13))

    def test_program_interface_count_is_verified(self):
        def count(program, interface, pname, out):
            out._obj.value = 4

        self.fn.side_effect = count
        header = struct.pack("<IQQQ", 0x92F5, 1, 0, 1)
        self.query(0x105, header + struct.pack("<I", 4))
        with self.assertRaisesRegex(ValueError, "value differs"):
            self.query(0x105, header + struct.pack("<I", 3))
