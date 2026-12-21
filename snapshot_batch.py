"""Bounded scratch upload batches for last-frame Vulkan snapshot playback."""

from struct import pack_into, unpack_from

from writer import PTR, call


# Match only the recorder's temporary staging copy into a new buffer. Images,
# fills, non-setup packets and unrecognized upload shapes keep their own waits.
_COPY = """
    vkCreateBuffer BufferRequirements vkBindBufferMemory
    vkCreateBuffer BufferRequirements vkAllocateMemory vkSetDebugUtilsObjectNameEXT
    vkBindBufferMemory vkSetDebugUtilsObjectNameEXT vkMapMemory MappedWrite vkUnmapMemory
    vkCreateCommandPool vkSetDebugUtilsObjectNameEXT vkAllocateCommandBuffers
    vkSetDebugUtilsObjectNameEXT vkBeginCommandBuffer vkCmdCopyBuffer vkEndCommandBuffer
    vkQueueBeginDebugUtilsLabelEXT vkQueueSubmit vkQueueWaitIdle vkQueueEndDebugUtilsLabelEXT
    vkDestroyCommandPool vkDestroyBuffer vkFreeMemory
""".split()
_TEMP = (1 << 64) - 65536
_APP_LIMIT = 1 << 63  # Stay away from shifted synthetic handle ranges.
_HOST = {'vkAllocateDescriptorSets', 'vkUpdateDescriptorSets', 'vkCreateDescriptorPool'}
_MAX_BYTES = 32 << 20
_MAX_COPIES = 64
_EARLY, _LATE = 0x100, 0x200
_DEPTH_READ, _DEPTH_WRITE = 0x200, 0x400


def _upload(p, device, queue):
    """Validate all lifetimes which would be extended past the recorded wait."""
    if not all((device, queue, p[0]['pCreateInfo'], p[3]['pCreateInfo'], p[5]['pAllocateInfo'],
                p[12]['pCreateInfo'], p[14]['pAllocateInfo'], p[9]['ppData'])):
        return None
    dst, src = p[0]['pBuffer'], p[3]['pBuffer']
    size = p[0]['pCreateInfo']['size']
    memory = p[2]['memory']
    offset = p[2]['memoryOffset']
    pool = p[12]['pCommandPool']
    allocation = p[5]['pAllocateInfo']['allocationSize']
    batch = p[20]
    if not (dst and src and pool and 0 < dst < _APP_LIMIT and 0 < memory < _APP_LIMIT
            and src >= _TEMP and pool >= _TEMP
            and 0 < size == p[3]['pCreateInfo']['size'] <= allocation <= _MAX_BYTES
            and not p[0]['pCreateInfo']['flags'] and not p[3]['pCreateInfo']['flags']
            and p[0]['pCreateInfo']['usage'] & 2 and p[3]['pCreateInfo']['usage'] == 1
            and p[1]['resource'] == p[2]['buffer'] == p[17]['dstBuffer'] == dst
            and p[4]['resource'] == p[7]['buffer'] == p[17]['srcBuffer'] == p[24]['buffer'] == src
            and p[5]['pMemory'] == p[7]['memory'] == p[9]['memory'] == p[11]['memory']
            == p[25]['memory'] == src and p[7]['memoryOffset'] == 0
            and p[9]['ppData'] == p[10]['pointer']
            and p[9]['offset'] == p[10]['offset'] == 0 and p[9]['size'] == size
            and (p[10]['external'] or p[10]['size'] == size)
            and p[12]['pCreateInfo']['queueFamilyIndex'] == 0 and p[14]['pAllocateInfo']['level'] == 0
            and p[14]['pAllocateInfo']['commandPool'] == p[23]['commandPool'] == pool
            and p[14]['pCommandBuffers'] == [pool]
            and p[16]['commandBuffer'] == p[17]['commandBuffer'] == p[18]['commandBuffer'] == pool
            and p[17]['pRegions'] == [dict(srcOffset=0, dstOffset=0, size=size)]
            and all(args.get('device', device) == device for args in p)
            and p[19]['queue'] == batch['queue'] == p[21]['queue'] == p[22]['queue'] == queue
            and not batch['fence'] and batch['submitCount'] == 1 and batch['pSubmits']):
        return None
    submit, = batch['pSubmits']
    if (submit['pCommandBuffers'] != [pool] or submit['waitSemaphoreCount']
            or submit['signalSemaphoreCount'] or submit['pNext']):
        return None
    return src, pool, dst, memory, offset, offset + size, allocation


def _barrier(copy, before):
    # Same queue. Order previous users before transfer writes and make all
    # completed transfers visible to subsequent users, even across submits.
    cmd, = unpack_from('<Q', copy, 4)
    stages = (0x10000, 0x1000) if before else (0x1000, 0x10000)
    access = (0x10000, 0x1000) if before else (0x1000, 0x18000)
    return call(126, 'QIIIIQQIQIIIQIQ', cmd, *stages, 0, 1, PTR, 1, 46, 0, *access, 0, 0, 0, 0)


class UploadBatches:
    """Plan edits only after a complete matched sequence has been decoded."""

    def __init__(self):
        self.pending = []
        self.window = []
        self.batches = []
        self.size = 0
        self.depth_stores = []

    def depth_sync(self, name, args, code, pos):
        # Extend parsed depth-only masks in the normalized playback copy.
        # A load/clear can run in early tests. Even a read-only subpass can
        # finish by storing the depth attachment in late tests.
        if name == 'VkImageMemoryBarrier' and args['subresourceRange']['aspectMask'] & 2:
            if args['oldLayout'] == 4 and args['srcAccessMask'] & _DEPTH_READ:
                self.depth_stores.append((pos + 12, args['srcAccessMask']))
        elif name == 'vkCmdPipelineBarrier':
            if args['srcStageMask'] & _LATE:
                for offset, src in self.depth_stores:
                    pack_into('<I', code, offset, src | _DEPTH_WRITE)
            self.depth_stores.clear()
            dst = args['dstStageMask']
            if dst & _LATE and any(b['dstAccessMask'] & (_DEPTH_READ | _DEPTH_WRITE)
                                   and b['subresourceRange']['aspectMask'] & 2
                                   for b in args['pImageMemoryBarriers'] or ()):
                pack_into('<I', code, pos + 12, dst | _EARLY)
        elif name == 'VkSubpassDependency':
            if args['dstStageMask'] & _LATE and args['dstAccessMask'] & _DEPTH_READ:
                pack_into('<I', code, pos + 20, args['dstAccessMask'] | _DEPTH_WRITE)

    def _flush(self):
        if len(self.pending) > 1:
            self.batches.append([start for start, _ in self.pending])
        self.pending = []
        self.size = 0

    def observe(self, index, setup, name, args, device, queue):
        if not self.window:
            if ((not setup and name.startswith('vkCmd')) or name in _HOST
                    or (setup and name == 'vkAllocateMemory' and 0 < (args['pMemory'] or 0) < _APP_LIMIT)):
                return  # Recorded commands do not execute until submission.
        if not setup or name != _COPY[len(self.window)]:
            self._flush()
            self.window = []
            if not setup or name != _COPY[0]:
                return
        self.window.append(args)
        if len(self.window) != len(_COPY):
            return
        match = _upload(self.window, device, queue)
        self.window = []
        if not match:
            self._flush()
            return
        src, pool, dst, mem, lo, hi, size = match
        # Normalization gives each synthetic object type a separate range.
        if (len(self.pending) >= _MAX_COPIES or self.size + size > _MAX_BYTES
                or any(src == b or pool == c or dst == d or (mem == m and lo < end and begin < hi)
                       for _, (b, c, d, m, begin, end, _) in self.pending)):
            self._flush()
        self.pending.append((index - len(_COPY) + 1, match))
        self.size += size

    def apply(self, reference, *, positions=None):
        """Translate the original batch starts if setup moved to a prefix."""
        self._flush()
        if not self.batches:
            return reference
        before, after, skip = {}, {}, set()
        for group in self.batches:
            if positions is not None:
                group = [positions[start] for start in group]
            first, last = group[0], group[-1]
            before[first + 17] = _barrier(reference[first + 17][0], True)
            before[last + 18] = _barrier(reference[last + 17][0], False)
            deferred = []
            for start in group[:-1]:
                skip.add(start + 21)  # Only the last queue wait remains.
                for j in range(start + 23, start + 26):
                    skip.add(j)
                    deferred.append(reference[j])
            after[last + 25] = deferred
        result = []
        for i, pair in enumerate(reference):
            if i in before:
                result.append((before[i], None))
            if i not in skip:
                result.append(pair)
            if i in after:
                result.extend(after[i])
        return result
