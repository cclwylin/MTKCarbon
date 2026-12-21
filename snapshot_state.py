"""Capture inter-frame GPU state with ordinary Vulkan transfers on lavapipe."""

from writer import PTR, buffer_records, call, pack

# Trace-local objects for the transfer, disjoint from synthetic setup handles.
STAGING, MEMORY, POOL, CMD, MAPPING, EXTRA_IMAGE = range(0x211000000010001, 0x211000000010007)
_SHADER_READ, _TRANSFER_SRC, _TRANSFER_DST = 5, 6, 7
_ALL = 0x10000
_IGNORED = 0xffffffff


def image_barrier(image, aspect, layer, old, new, src_access, dst_access):
    return (call(126, 'QIIIIQIQIQQ', CMD, _ALL, _ALL, 0, 0, 0, 0, 0, 1, PTR, 1)
            + pack('IQ6IQ5I', 45, 0, src_access, dst_access, old, new, _IGNORED, _IGNORED,
                   image, aspect, 0, 1, layer, 1))


def memory_barrier(src, dst):
    return call(126, 'QIIIIQQIQIIIQIQ', CMD, _ALL | 0x4000, _ALL | 0x4000, 0, 1, PTR, 1,
                46, 0, src, dst, 0, 0, 0, 0)


class History:
    """Track storage buffers and sampled attachments carried across the cut."""

    def __init__(self):
        self.buffers = {}
        self.images = {}
        self.sampled = {}
        self.rewritten = {}
        self.size = 0

    def observe(self, name, args, roi):
        if name == 'vkCmdPipelineBarrier':
            for barrier in args['pImageMemoryBarriers'] or ():
                image, layout = barrier['image'], barrier['newLayout']
                if image not in self.images:
                    continue
                # A shadow cube map can refresh just a few faces each frame.
                # A transition on one face does not discard the other faces.
                layers = self.images[image]['arrayLayers']
                region = barrier.get('subresourceRange', {})
                first, count = region.get('baseArrayLayer', 0), region.get('layerCount', 1)
                if count == 0xffffffff:  # VK_REMAINING_ARRAY_LAYERS
                    count = layers - first
                if not (0 <= first < first + count <= layers <= 2048):
                    raise ValueError('unsupported history layer range')
                mask = ((1 << count) - 1) << first
                if not roi:
                    old = self.sampled.get(image, 0)
                    self.sampled[image] = old | mask if layout == _SHADER_READ else old & ~mask
                elif layout in (1, 2, 3, 7):
                    self.rewritten[image] = self.rewritten.get(image, 0) | mask
        elif not roi:
            if name == 'vkCreateBuffer' and args['pCreateInfo']['usage'] & 0x20:
                self.buffers[args['pBuffer']] = args['pCreateInfo']
            elif name == 'vkDestroyBuffer':
                self.buffers.pop(args['buffer'], None)
            elif name == 'vkCreateImage' and args['pCreateInfo']['usage'] & 0x38:
                self.images[args['pImage']] = args['pCreateInfo']

    def _reserve(self, size):
        offset = self.size
        self.size += (size + 255) & ~255
        if size <= 0 or self.size > 512 << 20:
            raise ValueError('unsupported snapshot transfer size')
        return offset

    def transfers(self, upload):
        self.size = 0
        for buf, info in self.buffers.items():
            if info['usage'] & 3 != 3 or info['size'] % 4:
                raise ValueError('storage buffer needs aligned two-way transfers')
            offset = self._reserve(info['size'])
            src, dst, start, end = (STAGING, buf, offset, 0) if upload else (buf, STAGING, 0, offset)
            yield call(112, 'QQQIQQQQQ', CMD, src, dst, 1, PTR, 1, start, end, info['size'])
        for image, info in self.images.items():
            mask = self.sampled.get(image, 0) & ~self.rewritten.get(image, 0)
            if not mask:
                continue
            # Single-sample, single-level 2D history attachments only.
            bpp = {9: 1, 37: 4, 58: 4, 76: 2, 83: 4, 97: 8, 122: 4, 125: 4}.get(info['format'])
            extent = info['extent']
            if (not bpp or info['usage'] & 3 != 3 or info['mipLevels'] != 1
                    or info['samples'] != 1 or extent['depth'] != 1):
                raise ValueError('unsupported history image')
            aspect = 2 if info['format'] == 125 else 1
            w, h = extent['width'], extent['height']
            layout, access = (_TRANSFER_DST, 0x1000) if upload else (_TRANSFER_SRC, 0x800)
            copy = (call(115, 'QQQIIQQ', CMD, STAGING, image, layout, 1, PTR, 1) if upload
                    else call(116, 'QQIQIQQ', CMD, image, layout, STAGING, 1, PTR, 1))
            for layer in range(info['arrayLayers']):
                if not mask & (1 << layer):
                    continue
                offset = self._reserve(w * h * bpp)
                yield image_barrier(image, aspect, layer, _SHADER_READ, layout, 0x18000, access)
                yield copy + pack('Q12I', offset, 0, 0, aspect, 0, layer, 1, 0, 0, 0, w, h, 1)
                yield image_barrier(image, aspect, layer, layout, _SHADER_READ, access, 0x8000)

    def packets(self, device, queue, upload):
        """The upload's external MappedWrite contains the readback bytes."""
        copies = list(self.transfers(upload))
        if not copies:
            return []
        # Mesa lavapipe has a single HOST_VISIBLE | HOST_COHERENT memory type.
        mapping = call(23, 'QQQQIQIQ', device, MEMORY, 0, self.size, 0, PTR, 0, MAPPING)
        unmap = call(24, 'QQ', device, MEMORY)
        packets = [call(19, 'QI', queue, 0), *buffer_records(device, STAGING, self.size)]
        if upload:
            packets.extend([mapping, call(0x20003, 'QQQ', MAPPING, 0, (1 << 64) - 1), unmap])
        packets.extend([
            call(85, 'QQIQIIQQIQ', device, PTR, 39, 0, 0, 0, 0, PTR, 0, POOL),
            call(88, 'QQIQQIIQIQQ', device, PTR, 40, 0, POOL, 0, 1, PTR, 0, 1, CMD),
            call(90, 'QQIQIQI', CMD, PTR, 42, 0, 1, 0, 0),
            # Define alignment gaps as zero before copying individual resources.
            *([] if upload else [call(118, 'QQQQI', CMD, STAGING, 0, self.size, 0)]),
            memory_barrier(0x14000, 0x1800),
            *copies,
            memory_barrier(0x1000, 0xa000),
            call(91, 'QI', CMD, 0),
            call(18, 'QIQQIQIQQIQQQIQQI', queue, 1, PTR, 1, 4, 0, 0, 0, 0, 1, PTR, 1, CMD, 0, 0, 0, 0),
            call(19, 'QI', queue, 0),
        ])
        if not upload:
            packets.extend([mapping, unmap])
        packets.extend([call(86, 'QQQ', device, POOL, 0), call(51, 'QQQ', device, STAGING, 0),
                        call(22, 'QQQ', device, MEMORY, 0)])
        return packets
