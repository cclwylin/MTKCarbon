"""Off-device checks for the windowed snapshot Init / Frame ROI split."""

import unittest

from snapshot_batch import UploadBatches, _TEMP
from snapshot_setup import SetupOrder
from snapshot_trim import _sync, opcode
from snapshot_vk import OPCODES
from test_snapshot_batch import copy
from writer import call, pack


def window(load=2, width=16):
    extent = dict(width=16, height=8)
    image = 22
    command = _TEMP + 1
    submit = dict(fence=0, submitCount=1, pSubmits=[
        dict(waitSemaphoreCount=0, signalSemaphoreCount=0, commandBufferCount=1,
             pCommandBuffers=[command])])

    def barrier(old, new):
        return True, 'vkCmdPipelineBarrier', dict(
            commandBuffer=command, pBufferMemoryBarriers=None,
            pImageMemoryBarriers=[dict(image=image, oldLayout=old, newLayout=new)])

    return [
        (True, 'vkCreateSwapchainKHR', dict(pCreateInfo=dict(imageExtent=extent))),
        (True, 'vkGetSwapchainImagesKHR', dict(pSwapchainImages=[20, 21, image])),
        (False, 'vkCmdDraw', dict(commandBuffer=9)),
        (False, 'vkAcquireNextImageKHR', dict(pImageIndex=2, semaphore=13)),
        (True, 'vkAllocateMemory', dict(pMemory=_TEMP, pAllocateInfo=dict(allocationSize=512))),
        (True, 'vkCreateBuffer', dict(pBuffer=_TEMP)),
        (True, 'BufferRequirements', dict(resource=_TEMP)),
        (True, 'vkBindBufferMemory', dict(memory=_TEMP, memoryOffset=0, buffer=_TEMP)),
        barrier(0, 7),
        (True, 'vkCmdCopyBufferToImage', dict(commandBuffer=command, srcBuffer=_TEMP, dstImage=image)),
        (True, 'vkQueueSubmit', submit),
        (True, 'vkQueueWaitIdle', {}),
        barrier(7, 1000001002),
        (True, 'vkQueueSubmit', submit),
        (True, 'vkQueueWaitIdle', {}),
        (True, 'vkCreateImageView', dict(pCreateInfo=dict(image=image), pView=30)),
        (True, 'vkCreateRenderPass', dict(pCreateInfo=dict(pAttachments=[dict(loadOp=load)]),
                                         pRenderPass=31)),
        (True, 'vkCreateFramebuffer', dict(pCreateInfo=dict(attachmentCount=1, pAttachments=[30],
                                                           **extent), pFramebuffer=32)),
        (False, 'vkCmdBeginRenderPass', dict(commandBuffer=9, pRenderPassBegin=dict(
            renderPass=31, framebuffer=32, renderArea=dict(offset=dict(x=0, y=0),
                                                          extent=dict(width=width, height=8))))),
        (False, 'vkCmdDrawIndexed', dict(commandBuffer=9)),
        (False, 'vkQueuePresentKHR', {}),
    ]


def decode(rows):
    planner, batches, ref = SetupOrder(), UploadBatches(), []
    for i, (setup, name, args) in enumerate(rows):
        p = pack('IQ', OPCODES[name], i)
        if name == 'BufferRequirements':
            p += bytes(24) + pack('QQII', 512, 16, 1, 0)
        planner.observe(setup, name, args, p)
        batches.observe(i, setup, name, args, 1, 2)
        ref.append((p, b'payload' if name == 'vkCreateBuffer' else None))
    return planner, batches, ref


def replay(rows):
    planner, batches, ref = decode(rows)
    out, split = planner.schedule(ref, batches, 2, _sync)
    return ref, out, split, planner.report(out, split, [call(20, 'QI', 1, 0)])


class HoistSetup(unittest.TestCase):
    def test_trim_acquires_before_swap_upload_and_emits_no_bridge_in_roi(self):
        planner, batches, ref = decode(window())
        init, app, setup = planner.schedule_trim(ref[:2], ref[2:], 2, {}, batches, 2, _sync)
        self.assertEqual(setup, dict(hoisted=True, moved_records=14, acquire_in_init=True))
        self.assertEqual(init[:4], [ref[0], ref[1], ref[3], (_sync(2, wait=13), None)])
        self.assertEqual(init[4:-1], ref[4:-3])  # includes the paired data attachment
        self.assertEqual(init[-1], (_sync(2, signal=13), None))
        self.assertEqual(app, [ref[2], *ref[-3:]])

    def test_trim_later_frame_keeps_selected_acquire_and_restores_history_first(self):
        rows = window()
        split = len(rows)
        rows += [rows[2], (True, 'vkCreateDescriptorPool', dict(pDescriptorPool=58)),
                 (False, 'vkAcquireNextImageKHR', dict(pImageIndex=2, semaphore=71)), *rows[-3:]]
        planner, batches, ref = decode(rows)
        history = (call(0x20003, 'QQQ', 3, 0, (1 << 64) - 1), b'checkpoint')
        init, app, setup = planner.schedule_trim([history], ref[split:], split, {}, batches, 2, _sync)
        self.assertEqual(setup, dict(hoisted=True, moved_records=1, acquire_in_init=False))
        self.assertEqual(init, [history, ref[split + 1]])
        self.assertEqual(app, [ref[split], *ref[split + 2:]])

    def test_trim_cannot_use_an_earlier_frames_acquire_or_move_a_load(self):
        planner, batches, ref = decode(window())
        with self.assertRaisesRegex(ValueError, 'missing selected acquire'):
            planner.schedule_trim([], ref[4:], 4, {}, batches, 2, _sync)
        planner, batches, ref = decode(window(load=0))
        init, app, setup = planner.schedule_trim(ref[:2], ref[2:], 2, {}, batches, 2, _sync)
        self.assertFalse(setup['hoisted'])
        self.assertEqual(init + app, ref)

    def test_acquire_wait_before_upload_preserve_original_signal_and_app_order(self):
        ref, out, split, report = replay(window())
        self.assertTrue(report['hoisted'])
        self.assertEqual(out[:4], [ref[0], ref[1], ref[3], (_sync(2, wait=13), None)])
        self.assertEqual(out[4:split], ref[4:-3])
        self.assertEqual(out[split:], [ref[2], (_sync(2, signal=13), None), *ref[-3:]])
        self.assertEqual(report['init']['queue_wait_idle'], 2)
        self.assertEqual(report['frame_roi']['queue_wait_idle'], 0)
        self.assertEqual(report['frame_roi']['first_record'], split)
        self.assertEqual(report['teardown']['device_wait_idle'], 1)

    def test_retain_order_on_load_partial_render_or_late_descriptor_write(self):
        late = [(True, 'vkCreateDescriptorPool', dict(pDescriptorPool=8)),
                (True, 'vkAllocateDescriptorSets', dict(pAllocateInfo=dict(descriptorPool=8),
                                                        pDescriptorSets=[33])),
                (False, 'vkCmdDraw', dict(commandBuffer=9)),
                (True, 'vkUpdateDescriptorSets', dict(descriptorCopyCount=0, pDescriptorWrites=[
                    dict(dstSet=33, pImageInfo=None)]))]
        for rows in [window(load=0), window(width=8), late + window()]:
            ref, out, split, report = replay(rows)
            self.assertEqual(ref, out)
            self.assertIsNone(split)
            self.assertFalse(report['hoisted'])
            self.assertTrue(report['reason'])

    def test_reject_late_fill_setup_draw_or_submission_with_fence(self):
        for bad in ('late_fill', 'draw', 'fence'):
            rows = window()
            if bad == 'late_fill':
                rows.insert(8, (False, 'vkCmdDraw', dict(commandBuffer=9)))
                rows.insert(9, (True, 'vkCmdFillBuffer', dict(commandBuffer=_TEMP, dstBuffer=_TEMP)))
            elif bad == 'draw':
                rows.insert(8, (True, 'vkCmdDraw', dict(commandBuffer=_TEMP)))
            else:
                rows[10][2]['fence'] = 4
            ref, out, split, report = replay(rows)
            self.assertEqual(ref, out)
            self.assertIsNone(split)
            self.assertFalse(report['hoisted'])

    def test_original_batch_positions_follow_packets_into_init(self):
        # The first upload moves across an app draw. The second originally
        # followed another app draw. The recomputed indices must skip both.
        batches = UploadBatches()
        seq = [(False, 'vkCmdDraw', {})] + copy(1) + [(False, 'vkCmdDraw', {})] + copy(2)
        init, positions = [], {}
        for i, (setup, name, args) in enumerate(seq):
            batches.observe(i, setup, name, args, 1, 2)
            if setup:
                positions[i] = len(init)
                init.append((pack('IQ', OPCODES[name], i), None))
        out = batches.apply(init, positions=positions)
        ops = [opcode(p) for p, _ in out]
        self.assertEqual(ops.count(OPCODES['vkQueueWaitIdle']), 1)
        self.assertEqual(ops.count(OPCODES['vkCmdCopyBuffer']), 2)
        self.assertLess(ops.index(OPCODES['vkQueueWaitIdle']), ops.index(OPCODES['vkDestroyBuffer']))
