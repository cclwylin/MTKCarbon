"""Transfer parser controls for dEQP's transient buffers and empty arrays."""
import struct
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reader
import writer


class BufferLifetimes(unittest.TestCase):
    def setUp(self):
        self.trace = writer.encode({1: 16}, [[('fill', 1, 0, 16, 1)]])
        self.start = reader.blocks(self.trace)[1][0][0]
        self.pos = self.trace.index(writer.buffer(0x100000, 16))
        self.create = self.trace[self.pos:self.pos+100]

    def replace(self, value):
        data = bytearray(self.trace[:self.pos] + value + self.trace[self.pos+100:])
        struct.pack_into('<I', data, self.start - 4, len(data) - self.start)
        return data

    def test_empty_queue_family_indices(self):
        def make(count):
            return self.replace(self.create[:56] + struct.pack('<QQ', 1, count) + self.create[64:])
        self.assertEqual(reader.transfers(make(0)), reader.transfers(self.trace))
        with self.assertRaises(ValueError):
            reader.transfers(make(1))

    def test_reuse_after_destroy_only(self):
        destroy = writer.call(51, 'QQQ', writer.DEVICE, 0x100000, 0)
        valid = self.replace(self.create + destroy + self.create)
        self.assertEqual(reader.transfers(valid), reader.transfers(self.trace))
        with self.assertRaises(ValueError):
            reader.transfers(self.replace(self.create + self.create))


if __name__ == '__main__':
    unittest.main()
