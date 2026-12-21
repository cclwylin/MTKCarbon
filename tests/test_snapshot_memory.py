"""Check snapshot memory ordering with tiny synthetic packets and no GPU."""

from struct import pack
import unittest

from snapshot_memory import MemoryOrder


SCRATCH = (1 << 64) - 1


class SnapshotMemoryTests(unittest.TestCase):
    def setUp(self):
        self.guard = MemoryOrder()
        self.setup('vkAllocateMemory', pMemory=1, pAllocateInfo={'allocationSize': 128})

    def setup(self, name, **args):
        self.guard.observe(True, name, args, b'')

    def bind(self, handle, offset, kind='buffer', memory=1):
        # The normalized packet's handle need not equal the original handle.
        packet = bytes(36) + pack('<QQII', 32, 16, 1, 0)
        self.guard.observe(True, kind.title() + 'Requirements', {'resource': handle}, packet)
        self.setup('vkBind' + kind.title() + 'Memory', memory=memory, memoryOffset=offset,
                   **{kind: handle})

    def write(self, *, setup=False, ptr=7, offset=0, size=16, external=False):
        args = dict(pointer=ptr, offset=offset, size=size, external=external)
        self.guard.observe(setup, 'MappedWrite', args, b'')

    def test_binding_ranges_in_both_insertion_orders(self):
        self.bind(10, 32)
        self.bind(11, 0)
        self.bind(12, 96)
        for handle, offset, kind in ((13, 48, 'buffer'), (14, 80, 'image'),
                                     (15, 68, 'buffer'), (16, 112, 'image')):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                self.bind(handle, offset, kind)
        self.bind(17, 64)

    def test_setup_remap_before_first_frame_write_is_safe(self):
        self.bind(10, 0)
        self.setup('vkMapMemory', memory=1, ppData=6, offset=0, size=128)
        self.write(setup=True, ptr=6)
        self.setup('vkUnmapMemory', memory=1)
        self.setup('vkMapMemory', memory=1, ppData=7, offset=0, size=128)
        self.setup('vkCmdFillBuffer', dstBuffer=10)
        self.write()
        self.write(offset=16)
        with self.assertRaises(ValueError):
            self.setup('vkUnmapMemory', memory=1)
        with self.assertRaises(ValueError):
            self.write(setup=True)
        with self.assertRaises(ValueError):
            self.setup('vkCmdFillBuffer', dstBuffer=10)

    def test_write_requires_a_live_bounded_mapping(self):
        self.setup('vkMapMemory', memory=1, ppData=7, offset=32, size=16)
        with self.assertRaises(ValueError):
            self.write(ptr=8)
        with self.assertRaises(ValueError):
            self.write(offset=1)
        with self.assertRaises(ValueError):
            self.write(external=True)
        with self.assertRaises(ValueError):
            self.setup('vkMapMemory', memory=1, ppData=8, offset=0, size=16)

    def test_temporary_external_upload_and_late_transfer(self):
        self.bind(10, 0)
        self.setup('vkAllocateMemory', pMemory=SCRATCH, pAllocateInfo={'allocationSize': 32})
        self.bind(SCRATCH, 0, memory=SCRATCH)
        self.setup('vkMapMemory', memory=SCRATCH, ppData=6, offset=0, size=32)
        self.write(setup=True, ptr=6, external=True)
        self.setup('vkUnmapMemory', memory=SCRATCH)
        self.setup('vkCmdCopyBuffer', srcBuffer=SCRATCH, dstBuffer=10)
        self.setup('vkMapMemory', memory=1, ppData=7, offset=0, size=32)
        self.write()
        with self.assertRaises(ValueError):
            self.setup('vkCmdCopyBuffer', srcBuffer=SCRATCH, dstBuffer=10)
        self.setup('vkFreeMemory', memory=SCRATCH)
