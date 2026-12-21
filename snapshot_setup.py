"""Move independent window-snapshot setup packets before application replay.

The setup bit alone is insufficient. In particular, the player aliases the
three recorded swap images to one acquired image. A load of old swap contents
or a setup transfer into an already used resource must keep the original order.
"""

from collections import Counter
from struct import unpack_from

from snapshot_batch import _TEMP
from snapshot_memory import MemoryOrder
from snapshot_vk import OPCODES


# Snapshot decoding already restricts packet types. Only these commands can
# execute on a temporary command buffer in the movable setup prefix.
_TRANSFER = {'vkCmdFillBuffer', 'vkCmdCopyBuffer', 'vkCmdCopyBufferToImage',
             'vkCmdPipelineBarrier'}
_APP = {'vkQueueSubmit', 'vkWaitForFences', 'vkResetFences', 'vkResetCommandBuffer',
        'vkBeginCommandBuffer', 'vkEndCommandBuffer', 'vkAcquireNextImageKHR',
        'vkQueuePresentKHR', 'MappedWrite', 'vkCreateDescriptorPool',
        'vkAllocateDescriptorSets', 'vkUpdateDescriptorSets'}
_PRESENT = 1000001002


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


class SetupOrder:
    """Check a stable partition of the original calls, before changing any order."""

    def __init__(self):
        self.memory = MemoryOrder()
        self.flags = bytearray()
        self.reason = None
        self.waits = 0
        self.pools = set()
        self.fresh = set()
        self.images = ()
        self.extent = None
        self.swap = set()
        self.swap_views = {}
        self.discard_passes = set()
        self.swap_frames = {}
        self.current = None
        self.first_acquire = None
        self.last_acquire = None
        self.upload_acquire = None
        self.uploaded = set()
        self.transitioned = set()
        self.rendered = set()
        self.discarded = False
        self.uploading = set()
        self.pending = False

    def observe(self, setup, name, a, packet):
        if self.reason:
            return
        self.flags.append(setup)
        try:
            self.memory.observe(setup, name, a, packet)
            self._inspect(setup, name, a)
        except ValueError as exc:
            # An unproven reorder leaves the original setup placement intact.
            self.reason = str(exc)

    def _inspect(self, setup, name, a):
        if self.pending:
            _check(setup and name == 'vkQueueWaitIdle', 'unsynchronized setup submit')
            self.pending = False
            self.waits += 1
            return

        if not setup:
            self.fresh.clear()
            _check(name in _APP or name.startswith('vkCmd'), 'application resource lifetime')
            _check(name != 'vkCmdCopyBufferToImage' or a['dstImage'] not in self.swap,
                   'application copy to swap image')
        if name == 'vkCreateDescriptorPool' and setup:
            self.pools.add(a['pDescriptorPool'])
        elif name == 'vkAllocateDescriptorSets':
            _check((a['pAllocateInfo']['descriptorPool'] in self.pools) == setup,
                   'shared descriptor pool')
            if setup:
                self.fresh.update(a['pDescriptorSets'])
        elif name == 'vkUpdateDescriptorSets':
            _check(not a['descriptorCopyCount'], 'descriptor copies')
            for write in a['pDescriptorWrites'] or ():
                _check(not setup or write['dstSet'] in self.fresh, 'late descriptor update')
                _check(not any(i['imageView'] in self.swap_views for i in write['pImageInfo'] or ()),
                       'sampled swap image')
        elif name == 'vkCreateBuffer':
            self.fresh.add(a['pBuffer'])
        elif name == 'vkCreateImage':
            self.fresh.add(a['pImage'])
        elif name == 'vkAllocateMemory':
            self.fresh.add(a['pMemory'])
        elif name == 'MappedWrite' and setup:
            _check(self.memory.pointers[a['pointer']][0] in self.fresh, 'late setup memory write')
        elif name in ('vkDestroyBuffer', 'vkDestroyCommandPool'):
            _check(a['buffer' if name == 'vkDestroyBuffer' else 'commandPool'] >= _TEMP,
                   'persistent object retired in setup')
        elif name == 'vkQueueSubmit' and setup:
            _check(not a['fence'] and a['submitCount'] == 1, 'setup fence')
            submit, = a['pSubmits']
            _check(not submit['waitSemaphoreCount'] and not submit['signalSemaphoreCount']
                   and submit['commandBufferCount'] == 1 and submit['pCommandBuffers'][0] >= _TEMP,
                   'setup submit dependency')
            self.pending = True
        elif name in ('vkBeginCommandBuffer', 'vkEndCommandBuffer') or name.startswith('vkCmd'):
            _check((a['commandBuffer'] >= _TEMP) == setup, 'shared command buffer')
            if setup and name.startswith('vkCmd'):
                _check(name in _TRANSFER, 'non-transfer setup command')
                self._transfer(name, a)
        elif setup and name in ('vkAcquireNextImageKHR', 'vkQueuePresentKHR',
                                'vkQueueWaitIdle', 'vkWaitForFences', 'vkResetFences',
                                'vkResetCommandBuffer'):
            raise ValueError('unexpected setup synchronization')
        self._window(name, a)

    def _transfer(self, name, a):
        # Ordinary objects must be created and initialized within a single
        # uninterrupted setup run. No earlier draw can have used them.
        if name in ('vkCmdCopyBuffer', 'vkCmdCopyBufferToImage'):
            _check(a['srcBuffer'] >= _TEMP, 'copy from application buffer')
        if name in ('vkCmdCopyBuffer', 'vkCmdFillBuffer'):
            _check(a['dstBuffer'] in self.fresh, 'late buffer initialization')
        elif name == 'vkCmdCopyBufferToImage':
            image = a['dstImage']
            if image in self.swap:
                _check(image == self.current and image in self.uploading and image not in self.uploaded
                       and image not in self.rendered, 'late swap image upload')
                self.uploaded.add(image)
                self.upload_acquire = self.last_acquire
            else:
                _check(image in self.fresh, 'late image initialization')
        elif name == 'vkCmdPipelineBarrier':
            for b in a['pBufferMemoryBarriers'] or ():
                _check(b['buffer'] in self.fresh, 'late buffer dependency')
            for b in a['pImageMemoryBarriers'] or ():
                image = b['image']
                if image not in self.swap:
                    _check(image in self.fresh, 'late image transition')
                    continue
                _check(image == self.current and image not in self.transitioned,
                       'unexpected swap image transition')
                if image in self.uploaded:
                    _check((b['oldLayout'], b['newLayout']) == (7, _PRESENT), 'swap final layout')
                    self.transitioned.add(image)
                else:
                    _check((b['oldLayout'], b['newLayout']) == (0, 7), 'swap upload layout')
                    self.uploading.add(image)

    def _window(self, name, a):
        if name == 'vkCreateSwapchainKHR':
            self.extent = a['pCreateInfo']['imageExtent']
        elif name == 'vkGetSwapchainImagesKHR':
            self.swap = set(a['pSwapchainImages'])
            self.images = a['pSwapchainImages']
        elif name == 'vkAcquireNextImageKHR':
            self.current = self.images[a['pImageIndex']]
            self.discarded = False
            self.last_acquire = len(self.flags) - 1, a['semaphore']
            if self.first_acquire is None:
                self.first_acquire = self.last_acquire
        elif name == 'vkCreateImageView' and a['pCreateInfo']['image'] in self.swap:
            self.swap_views[a['pView']] = a['pCreateInfo']['image']
        elif name == 'vkCreateRenderPass':
            attachments = a['pCreateInfo']['pAttachments'] or ()
            if len(attachments) == 1 and attachments[0]['loadOp'] in (1, 2):  # CLEAR / DONT_CARE
                self.discard_passes.add(a['pRenderPass'])
        elif name == 'vkCreateFramebuffer':
            info = a['pCreateInfo']
            if self.swap_views.keys() & set(info['pAttachments'] or ()):
                _check(info['attachmentCount'] == 1 and self.extent == dict(
                    width=info['width'], height=info['height']), 'mixed or partial swap framebuffer')
                self.swap_frames[a['pFramebuffer']] = self.swap_views[info['pAttachments'][0]]
        elif name == 'vkCmdBeginRenderPass':
            info = a['pRenderPassBegin']
            if info['framebuffer'] in self.swap_frames:
                area = info['renderArea']
                _check(self.swap_frames[info['framebuffer']] == self.current
                       and self.current in self.transitioned and info['renderPass'] in self.discard_passes
                       and area['offset'] == dict(x=0, y=0) and area['extent'] == self.extent,
                       'swap contents must be discarded over the entire image')
                self.rendered.add(self.current)
                self.discarded = True
        elif name == 'vkQueuePresentKHR':
            _check(self.discarded, 'no discard pass for swap image')
            self.current = None

    def schedule(self, reference, batches, queue, sync):
        """Return the replay stream and its first application record index."""
        if self.reason or self.pending or not self.waits or not self.first_acquire:
            return batches.apply(reference), None
        acquire, semaphore = self.first_acquire
        init, frames, positions = [], [], {}
        for i, pair in enumerate(reference):
            if self.flags[i]:
                positions[i] = len(init)
                init.append(pair)
            elif i == acquire:
                # Own the single normalized swap image before the first copy.
                # Consume WSI's signal now, then reproduce it at the recorded
                # acquire point for the unchanged application submit.
                init.extend((pair, (sync(queue, wait=semaphore), None)))
                frames.append((sync(queue, signal=semaphore), None))
            else:
                frames.append(pair)
        init = batches.apply(init, positions=positions)
        return init + frames, len(init)

    def schedule_trim(self, init, roi, split, positions, batches, queue, sync):
        """Partition the selected frame after history restoration, before UID assignment.

        Prior frames have already lost their acquires and presentation work.
        Only the selected frame's own swap upload can need an early acquire.
        """
        if self.reason or self.pending or not self.waits or not self.last_acquire:
            return init, roi, dict(hoisted=False, reason=self.reason or 'no complete upload sequence')
        _check(len(self.flags) == split + len(roi), 'incomplete selected frame')
        acquire, semaphore = self.last_acquire
        early = self.last_acquire == self.upload_acquire
        _check(split <= acquire < len(self.flags), 'missing selected acquire')
        app = []
        for i, pair in enumerate(roi, split):
            if self.flags[i]:
                positions[i] = len(init)
                init.append(pair)
            elif early and i == acquire:
                init.extend((pair, (sync(queue, wait=semaphore), None)))
            else:
                app.append(pair)
        if early:
            # Recreate the recorded acquire signal before entering the frame.
            init.append((sync(queue, signal=semaphore), None))
        init = batches.apply(init, positions=positions)
        return init, app, dict(hoisted=True, moved_records=sum(self.flags[split:]),
                               acquire_in_init=early)

    def report(self, reference, split, close):
        """Index the actual native records, excluding the file header."""
        if split is None:
            return dict(hoisted=False, reason=self.reason or 'no complete upload sequence')

        def region(first, packets):
            counts = Counter(unpack_from('<I', p)[0] for p in packets)
            return dict(first_record=first, record_count=sum(counts.values()),
                        queue_wait_idle=counts[OPCODES['vkQueueWaitIdle']],
                        device_wait_idle=counts[OPCODES['vkDeviceWaitIdle']],
                        wait_for_fences=counts[OPCODES['vkWaitForFences']],
                        queue_submits=counts[OPCODES['vkQueueSubmit']])

        return dict(hoisted=True, indexing='zero-based native replay records',
                    source_setup_records=sum(self.flags), source_setup_queue_wait_idle=self.waits,
                    init=region(0, (p for p, _ in reference[:split])),
                    frame_roi=region(split, (p for p, _ in reference[split:])),
                    teardown=region(len(reference), close))
