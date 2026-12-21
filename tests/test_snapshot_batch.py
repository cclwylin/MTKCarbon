"""Lifetime and dependency checks for the window snapshot upload fast path."""

from struct import unpack_from
import unittest

import snapshot_batch as batch
from snapshot_vk import OPCODES
from writer import pack


def copy(index, size=64):
    """Only the fields used by the planner are needed for this unit test."""
    dst, src = index + 10, (1 << 64) - 1 - index
    p = [{} for _ in batch._COPY]
    p[0] = dict(pBuffer=dst, pCreateInfo=dict(size=size, usage=0x82, flags=0))
    p[1] = dict(resource=dst)
    p[2] = dict(buffer=dst, memory=3, memoryOffset=index * size)
    p[3] = dict(pBuffer=src, pCreateInfo=dict(size=size, usage=1, flags=0))
    p[4] = dict(resource=src)
    p[5] = dict(pMemory=src, pAllocateInfo=dict(allocationSize=size))
    p[7] = dict(buffer=src, memory=src, memoryOffset=0)
    p[9] = dict(memory=src, ppData=11, size=size, offset=0)
    p[10] = dict(pointer=11, size=size, offset=0, external=False)
    p[11] = dict(memory=src)
    p[12] = dict(pCommandPool=src, pCreateInfo=dict(queueFamilyIndex=0))
    p[14] = dict(pAllocateInfo=dict(commandPool=src, level=0), pCommandBuffers=[src])
    p[16] = p[18] = dict(commandBuffer=src)
    p[17] = dict(commandBuffer=src, srcBuffer=src, dstBuffer=dst,
                 pRegions=[dict(srcOffset=0, dstOffset=0, size=size)])
    p[20] = dict(queue=2, fence=0, submitCount=1, pSubmits=[
        dict(pCommandBuffers=[src], waitSemaphoreCount=0, signalSemaphoreCount=0, pNext=None)])
    p[19] = p[21] = p[22] = dict(queue=2)
    p[23] = dict(commandPool=src)
    p[24] = dict(buffer=src)
    p[25] = dict(memory=src)
    return [(True, name, args) for name, args in zip(batch._COPY, p)]


def plan(packets):
    planner = batch.UploadBatches()
    reference = []
    for i, (setup, name, args) in enumerate(packets):
        planner.observe(i, setup, name, args, 1, 2)
        reference.append((pack('IQ', OPCODES[name], i), b'upload' if name == 'MappedWrite' else None))
    return planner.apply(reference), reference


class TransferBatches(unittest.TestCase):
    def test_keep_submits_defer_cleanup_and_add_barriers(self):
        replay, original = plan(copy(0) + [(False, 'vkCmdDraw', {})] + copy(1))
        ops = [unpack_from('<I', packet)[0] for packet, _ in replay]
        self.assertEqual(ops.count(OPCODES['vkQueueSubmit']), 2)
        self.assertEqual(ops.count(OPCODES['vkQueueWaitIdle']), 1)
        last_wait = ops.index(OPCODES['vkQueueWaitIdle'])
        for op in ('vkDestroyCommandPool', 'vkDestroyBuffer', 'vkFreeMemory'):
            self.assertGreater(ops.index(OPCODES[op]), last_wait)
        barriers = [unpack_from('<QII', p, 4) for p, _ in replay if len(p) > 12]
        self.assertEqual(barriers, [(17, 0x10000, 0x1000), (44, 0x1000, 0x10000)])
        self.assertEqual([a for a in replay if a[1]], [a for a in original if a[1]])

    def test_never_cross_a_submit_wait_or_host_update(self):
        for name in ('vkQueueSubmit', 'vkWaitForFences', 'vkQueueWaitIdle', 'MappedWrite'):
            with self.subTest(name=name):
                self.assert_unchanged(copy(0) + [(False, name, {})] + copy(1))

    def assert_unchanged(self, rows):
        replay, original = plan(rows)
        self.assertEqual(replay, original)

    def test_budget_overlaps_and_unknown_shapes_retain_all_waits(self):
        self.assert_unchanged(copy(0) + copy(0))
        self.assert_unchanged(copy(0, 20 << 20) + copy(1, 20 << 20))
        for i, updates in [(2, dict(memoryOffset=32)), (3, dict(pCreateInfo=None)),
                           (10, dict(size=4)), (20, dict(fence=9)), (21, dict(queue=3)),
                           (24, dict(buffer=4)), (25, dict(memory=5))]:
            with self.subTest(packet=i):
                group = copy(1)
                group[i][2].update(updates)
                self.assert_unchanged(copy(0) + group)
        group = copy(1)
        group[21] = (False, *group[21][1:])
        self.assert_unchanged(copy(0) + group)

    def test_depth_masks_are_limited_to_relevant_stages_and_aspects(self):
        for aspect, stages, expected in [(1, 0x200, bytes(128)), (2, 0x80, bytes(128)),
                                         (2, 0x200, None)]:
            planner = batch.UploadBatches()
            data = bytearray(128)
            image = dict(oldLayout=4, srcAccessMask=0x210, dstAccessMask=0x600,
                         subresourceRange=dict(aspectMask=aspect))
            planner.depth_sync('VkImageMemoryBarrier', image, data, 64)
            args = dict(srcStageMask=stages, dstStageMask=stages, pImageMemoryBarriers=[image])
            planner.depth_sync('vkCmdPipelineBarrier', args, data, 4)
            if expected is None:
                self.assertEqual(unpack_from('<I', data, 16), (0x300,))
                self.assertEqual(unpack_from('<I', data, 76), (0x610,))
            else:
                self.assertEqual(data, expected)
        planner.depth_sync('VkSubpassDependency', dict(dstStageMask=0x200, dstAccessMask=0x390), data, 0)
        self.assertEqual(unpack_from('<I', data, 20), (0x790,))
