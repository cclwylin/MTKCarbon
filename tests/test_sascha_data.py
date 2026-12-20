"""Unit fixtures for partial Vulkan command indexing, without a driver."""
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

from sascha_data import extract, replace
from writer import call, field, metadata, pack


def recording(handle, body):
    begin = call(90, 'QQIQIQI', handle, 1, 42, 0, 0, 0, 0)
    return begin + body + call(91, 'QI', handle, 0)


def part(*blocks, worker_id=None):
    header = metadata()
    if worker_id is not None:
        header = header[:12] + field(2, field(1, pack('Q', worker_id)))
    return header + b''.join(pack('I', len(block)) + block for block in blocks)


class SaschaDataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'base.pvrcbn'
        self.out = Path(tmp.name) / 'out.pvrcbn'

    def bundle(self, *parts):
        with ZipFile(self.base, 'w', ZIP_DEFLATED) as archive:
            for i, raw in enumerate(parts):
                archive.writestr(f'{i}.calls.pvrcbn.part', raw)
            archive.writestr('0.data.pvrcbn.part', b'auxiliary payload')

    def test_count_reduction_crosses_block_boundary(self):
        # Split a 64-bit command buffer token into two blocks. The same draw
        # outside a command buffer recording must be ignored and preserved.
        draw = call(107, 'QIIIiI', 77, 3, 1, 0, -7, 0)
        raw = recording(77, draw)
        self.bundle(part(draw + raw[:56], raw[56:]))
        self.assertEqual(extract(self.base), [('DrawIndexed', 0, 3, 1, 0, -7, 0)])
        commands = [('DrawIndexed', 0, 0, 1, 0, -7, 0)]
        replace(self.base, self.out, commands)
        self.assertEqual(extract(self.out), commands)
        with ZipFile(self.out) as z:
            self.assertEqual(z.read('0.data.pvrcbn.part'), b'auxiliary payload')
            self.assertIn(draw, z.read('0.calls.pvrcbn.part'))

    def test_reject_operand_or_buffer_change(self):
        self.bundle(part(recording(5, call(106, 'QIIII', 5, 3, 1, 0, 0))))
        for row in [('Draw', 1, 3, 1, 0, 0), ('Draw', 0, 4, 1, 0, 0),
                    ('Draw', 0, 3, 1, 1, 0), ('Draw', 0, -1, 1, 0, 0)]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                replace(self.base, self.out, [row])
            self.assertFalse(self.out.exists())

    def test_worker_uid_order(self):
        def draw(cmd):
            return recording(cmd, call(106, 'QIIII', cmd, cmd, 1, 0, 0))
        primary = part(draw(1) + pack('II', 1, 160) + draw(4))
        worker = part(pack('II', 1, 110) + draw(2) + pack('II', 1, 140) + draw(2),
                      worker_id=1001)
        other = part(pack('II', 1, 120) + draw(3), worker_id=1002)
        self.bundle(primary, worker, other)
        rows = extract(self.base)
        self.assertEqual([r[1:3] for r in rows], [(0,1), (1,2), (2,3), (1,2), (3,4)])
        replace(self.base, self.out, rows)
        self.assertEqual(extract(self.out), rows)

    def test_indirect_and_extension_fields(self):
        body = call(108, 'QQQII', 98, 712, 4, 20, 16)
        body += call(109, 'QQQII', 98, 713, 8, 30, 20)
        body += call(110, 'QIII', 98, 1, 2, 3)
        body += call(111, 'QQQ', 98, 714, 12)
        body += call(578, 'QIII', 98, 4, 2, 1)
        tables = pack('4Q', 100, 8192, 32, 32) * 3 + pack('4Q', 101, 0, 0, 0)
        body += call(410, 'Q', 98) + tables + pack('III', 160, 90, 1)
        raw = part(recording(98, body))
        self.bundle(raw)
        expected = [('DrawIndirect', 0, 4, 20, 16), ('DrawIndexedIndirect', 0, 8, 30, 20),
                    ('Dispatch', 0, 1, 2, 3), ('DispatchIndirect', 0, 12),
                    ('DrawMeshTasksEXT', 0, 4, 2, 1), ('TraceRaysKHR', 0, 160, 90, 1)]
        self.assertEqual(extract(self.base), expected)
        with self.assertRaises(ValueError):
            replace(self.base, self.out, expected[:-1] + [('TraceRaysKHR', 0, 80, 90, 1)])
        replace(self.base, self.out, expected)
        with ZipFile(self.out) as archive:
            self.assertEqual(archive.read('0.calls.pvrcbn.part'), raw)
        self.bundle(raw.replace(tables, bytes(len(tables))))
        with self.assertRaises(ValueError):
            extract(self.base)
