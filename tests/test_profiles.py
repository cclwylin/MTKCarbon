from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

import bundle
import clear
import clear_writer
import compute
import reader
import transfer
import writer


ROOT = Path(__file__).resolve().parents[1]


class WireTests(unittest.TestCase):
    def setUp(self):
        self.data = writer.encode({5: 16}, [[('fill', 5, 4, 8, 0x11223344)]])

    def test_metadata_and_call_layout(self):
        info = reader.index(self.data)
        self.assertEqual(info['version'], '0.17')
        hit, = info['candidates']
        self.assertEqual(hit['name'], 'vkCmdFillBuffer')
        self.assertEqual(struct.unpack_from('<IQQQQI', self.data, hit['offset']),
                         (0x04000076, 0x200000, 0x100000, 4, 8, 0x11223344))
        sizes, batches = reader.transfers(self.data)
        self.assertEqual(sizes, {0x100000: 16})
        self.assertEqual(batches, [[('fill', 0x100000, 4, 8, 0x11223344)]])

    def test_truncation_and_unknown_record(self):
        for part in (b'', self.data[:15], self.data[:-4], self.data+b'\0'):
            with self.assertRaises(ValueError):
                reader.blocks(part)
        pos = reader.index(self.data)['candidates'][0]['offset']
        corrupt = self.data[:pos] + b'\xff' + self.data[pos+1:]
        with self.assertRaises(ValueError):
            reader.transfers(corrupt)

    def test_validation(self):
        for op in (('fill', 5, 8, 12, 0), ('fill', 5, 0, 3, 0),
                   ('copy', 5, 5, 0, 2, 4), ('update', 5, 0, 4, b'abc'),
                   ('update', 6, 0, 4, b'abcd')):
            with self.assertRaises(ValueError):
                transfer.validate({5: 16}, [[op]])

    def test_reject_wrong_compute_profile(self):
        with self.assertRaises(ValueError):
            compute.run(self.data)

    def test_odd_host_write(self):
        data = writer.encode({1: 7}, [[('host', 1, 0, 7, b'abcdefg'), ('fill', 1, 0, 4, 0)]])
        self.assertEqual(transfer.run(data), [b'\0'*4 + b'efg'])

    def test_multiple_submits(self):
        data = writer.encode({3: 16, 4: 16}, [
            [('fill', 3, 0, 16, 0xffffffff), ('update', 3, 4, 4, b'ABCD')],
            [('copy', 3, 4, 0, 0, 16)]])
        self.assertEqual(transfer.run(data), [b'\xff'*4 + b'ABCD' + b'\xff'*8]*2)

    def test_clear_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'test.pvrcbn'
            clear_writer.write(path, 33, 17, (1., 0., 0.5, 0.25))
            part = next(bundle.read_parts(path))[1]
            self.assertEqual(clear.run(part), (33, 17, bytes((255, 0, 128, 64))*33*17))

    def test_live_record_and_play(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'test.pvrcbn'
            app = ROOT/'examples/fill'
            cli = ROOT/'MTKCarbon'
            result = path.with_suffix('.bin')
            cmd = [cli, 'record', '-o', path, '--', app, '0xaabbccdd', '37']
            subprocess.run(cmd, check=True, capture_output=True)
            subprocess.run([cli, 'play', path, '-o', result], check=True, capture_output=True)
            self.assertEqual(result.read_bytes(), b'\xdd\xcc\xbb\xaa' * 37)
            original = path.read_bytes()
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertEqual(path.read_bytes(), original)
