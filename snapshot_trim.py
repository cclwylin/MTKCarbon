"""Direct single-frame trim of the windowed Carbon 0.17 Vulkan snapshot profile."""

import json
import struct

import full
import full_stream
import trim_regions
from snapshot_state import EXTRA_IMAGE, History, MAPPING, STAGING
from snapshot_vk import Decoder, OPCODES
from writer import call, pack, PTR

_NAMES = {v: k for k, v in OPCODES.items()}
_NAMES.update(trim_regions._INTERNAL)
_SETUP = 0x10000
_SYNTHETIC = (1 << 64) - 65536
# The snapshot reuses the same temporary token across Vulkan object types.
# The full player has one handle table, so give each type its own range.
_GROUP = {'buffer': 1, 'srcBuffer': 1, 'dstBuffer': 1, 'pBuffer': 1,
          'memory': 2, 'pMemory': 2, 'commandPool': 3, 'pCommandPool': 3,
          'commandBuffer': 4, 'pCommandBuffers': 4}
_DEBUG_GROUP = {9: 1, 8: 2, 25: 3, 6: 4}
# The original display, window and manifests occupy five UIDs before the device.
_SOURCE_DEVICE = 5
# Aztec High's 60-frame source exceeds the native player limit. We still
# decode and validate its tail, but only submit through the requested cut.
_MAX_SOURCE_RECORDS = 1_000_000
_MAX_REPLAY_RECORDS = 500_000  # native/play_main.hpp


def require(ok, reason):
    if not ok:
        raise ValueError(f'unsupported Vulkan snapshot: {reason}')


def opcode(packet):
    return struct.unpack_from('<I', packet)[0]


def _sync(queue, *, wait=0, signal=0):
    """Consume a present semaphore or signal an acquire without presenting."""
    header = call(18, 'QIQQIQI', queue, 1, PTR, 1, 4, 0, int(bool(wait)))
    waits = pack('QQQQQI', PTR, 1, wait, PTR, 1, 0x10000) if wait else bytes(16)
    signals = pack('QQQ', PTR, 1, signal) if signal else bytes(8)
    return header + waits + pack('IQI', 0, 0, int(bool(signal))) + signals + bytes(12)


class Stream(Decoder):
    """Convert setup packets field by field, leaving opaque payloads untouched."""

    def __init__(self, data):
        super().__init__(data)
        self.code = bytearray(data)
        self.device = self.queue = self.surface = self.swap = 0
        self.images = ()
        self.acquired = self.semaphore = self.pending = None
        self.history = History()
        self.batches = None
        self.order = None
        self.total = 0
        # Each entry holds exactly one complete packet and its optional data
        # record. The reference holds the first acquired image until the cut.
        # The output acquires only in the selected frame.
        self.reference = []
        self.init = []
        self.init_positions = None
        self.roi = []
        self.source_start = None

    def plan_setup(self, *, trim=False):
        from snapshot_batch import UploadBatches
        from snapshot_setup import SetupOrder

        self.batches = UploadBatches()
        self.order = SetupOrder()
        if trim:
            self.init_positions = {}

    def header(self):
        # Replace only the extension entry in the parsed instance create info.
        require(self.xcb_extension is not None, 'missing XCB extension')
        start, end = self.xcb_extension
        instance = (self.stream[self.instance_offset + 4:start] + pack('Q', 23)
                    + b'VK_EXT_headless_surface\0' + self.stream[end:self.manifest_offset])
        manifest = self.stream[self.manifest_offset + 4:self.start]
        return [call(0, '') + instance, call(0x20000, '') + manifest,
                call(2, 'QQQIIQQ', self.instance, PTR, PTR, 0, 1, 1, self.physical)]

    def field(self, f, args, depth):
        name, typ, mode, size = f
        begin = self.pos
        value = super().field(f, args, depth)
        if value is None:
            return value
        if name in ('minImageCount', 'compositeAlpha', 'presentMode', 'pImageIndex',
                    'pSwapchainImageCount', 'pImageIndices'):
            normalized = {'minImageCount': 4, 'compositeAlpha': 1, 'presentMode': 2,
                          'pImageIndex': 0, 'pSwapchainImageCount': 4, 'pImageIndices': 0}
            if size:
                require(len(value) == 1, 'multiple swapchains in one present')
            struct.pack_into('<I', self.code, self.pos - 4, normalized[name])
        if typ == 'Q':
            group = (_DEBUG_GROUP.get(args.get('objectType')) if name == 'objectHandle'
                     else _GROUP.get(name))
            values = value if size else (value,)
            for i, token in enumerate(values):
                new = token
                if group and token >= _SYNTHETIC:
                    new -= group << 32
                elif name in ('image', 'dstImage', 'srcImage') and token in self.images:
                    new = self.images[0]
                elif STAGING <= token <= EXTRA_IMAGE:
                    raise ValueError('reserved checkpoint token already in use')
                if new != token:
                    pos = self.pos - 8 * (len(values) - i)
                    require(pos >= begin and struct.unpack_from('<Q', self.stream, pos)[0] == token,
                            'unexpected handle field')
                    struct.pack_into('<Q', self.code, pos, new)
        return value

    def fields(self, name, layout, depth, result_type='v'):
        pos = self.pos
        args, result = super().fields(name, layout, depth, result_type)
        # Some synthetic upload commands have an image tag on a buffer barrier.
        if name == 'VkBufferMemoryBarrier' and args['sType'] == 45:
            struct.pack_into('<I', self.code, pos, 44)
        if self.batches is not None:
            self.batches.depth_sync(name, args, self.code, pos)
        if name == 'VkImageMemoryBarrier' and args['image'] in self.images:
            self.swap_barrier = pos
        return args, result

    def _normalize(self, start, name, args):
        struct.pack_into('<I', self.code, start, self.opcode)
        if name == 'vkCreateDevice':
            require(not self.device, 'multiple devices')
            self.device = args['pDevice']
        elif name == 'vkGetDeviceQueue':
            require(not self.queue and args['queueFamilyIndex'] == args['queueIndex'] == 0,
                    'expected a single queue in family zero')
            self.queue = args['pQueue']
        elif name == 'BufferRequirements' and args['resource'] >= _SYNTHETIC:
            struct.pack_into('<Q', self.code, start + 12, args['resource'] - (1 << 32))
        elif name == 'vkCreateXcbSurfaceKHR':
            require(not self.surface, 'multiple surfaces')
            self.surface = args['pSurface']
            return call(0x15f, 'QQIQIQQiQ', self.instance, PTR, 1000256000, 0, 0, 0, PTR, 0, self.surface)
        elif name == 'vkCreateSwapchainKHR':
            info = args['pCreateInfo']
            require(not self.swap and self.surface and info['surface'] == self.surface
                    and info['imageArrayLayers'] == 1 and info['imageFormat'] in (37, 44)
                    and info['imageUsage'] & 0x13 == 0x13 and args['imageCount'] == 3,
                    'expected one three-image RGBA8/BGRA8 swapchain')
            self.swap = args['pSwapchain']
            self.extent = tuple(info['imageExtent'][k] for k in ('width', 'height'))
            struct.pack_into('<I', self.code, self.pos - 4, 4)
        elif name == 'vkGetSwapchainImagesKHR':
            self.images = args['pSwapchainImages']
            require(self.swap and args['swapchain'] == self.swap and self.images
                    and len(set(self.images)) == len(self.images) == 3, 'swapchain image list')
            # A four-image FIFO headless swapchain. Only index zero is acquired.
            struct.pack_into('<Q', self.code, self.pos - 8 * (len(self.images) + 1), 4)
            return bytes(self.code[start:self.pos]) + pack('Q', EXTRA_IMAGE)
        return bytes(self.code[start:self.pos])

    def _submit(self, args):
        # Remove only the WSI wait/signal pair from an earlier frame. Its
        # command buffer and fence still drive the recorded reset sequence.
        for batch in args['pSubmits'] or ():
            if self.semaphore and self.semaphore in (batch['pWaitSemaphores'] or ()):
                require(args['submitCount'] == 1 and batch['waitSemaphoreCount'] == 1
                        and batch['commandBufferCount'] == 1 and batch['signalSemaphoreCount'] == 1
                        and self.pending is None, 'ambiguous presentation submission')
                self.pending, = batch['pSignalSemaphores']
                cmd, = batch['pCommandBuffers']
                return call(18, 'QIQQIQIQQIQQQIQQI', self.queue, 1, PTR, 1, 4, 0, 0, 0, 0, 1,
                            PTR, 1, cmd, 0, 0, args['fence'], 0)
        return None

    def _select(self, name, args, data, target):
        ref = out = data
        roi = self.total == target
        setup = bool(self.wire_opcode & _SETUP)
        if name == 'vkAcquireNextImageKHR':
            index = args['pImageIndex']
            require(self.acquired is None and args['swapchain'] == self.swap and self.queue
                    and args['semaphore'] and not args['fence'] and index < len(self.images),
                    'unpaired or unsupported acquire')
            self.acquired = index
            self.semaphore = args['semaphore']
            self.fresh = True
            if self.total:
                ref = _sync(self.queue, signal=self.semaphore)
            if not roi:
                out = None
        elif name == 'vkQueueSubmit':
            require(args['queue'] == self.queue, 'multiple queues')
            stripped = self._submit(args)
            if not roi and stripped:
                out = stripped
        elif name == 'vkQueuePresentKHR':
            info = args['pPresentInfo']
            require(self.pending and args['queue'] == self.queue and info['pResults'] is None
                    and info['pSwapchains'] == [self.swap] and info['pImageIndices'] == [self.acquired]
                    and info['pWaitSemaphores'] == [self.pending], 'unpaired present')
            if not roi:
                ref, out = _sync(self.queue, wait=self.pending), None
            self.acquired = self.semaphore = self.pending = None
        elif name == 'vkCmdPipelineBarrier' and self.swap_barrier is not None:
            require(self.acquired is not None and args['imageMemoryBarrierCount'] == 1
                    and not args['bufferMemoryBarrierCount'] and not args['memoryBarrierCount'],
                    'mixed swapchain barrier')
            if not roi:
                out = None
            elif self.fresh:
                # The output acquires its first image here, with undefined contents.
                require(args['pImageMemoryBarriers'][0]['oldLayout'] in (0, 1000001002),
                        'swapchain content dependency')
                pos = self.swap_barrier - self.offset + 20  # VkImageMemoryBarrier.oldLayout
                out = data[:pos] + pack('I', 0) + data[pos + 4:]
            self.fresh = False
        elif not roi:
            # Preserve transfers, render-pass layout transitions, descriptor
            # updates, and synchronization. Drop the earlier shading work and
            # the final swapchain pass, which can have no visible presentation.
            if name.startswith(('vkCmdDraw', 'vkCmdDispatch', 'vkCmdBind', 'vkCmdSet', 'vkCmdPush')):
                out = None
            elif name == 'vkCmdCopyBufferToImage' and args['dstImage'] in self.images:
                out = None
            elif self.acquired is not None and not setup and name.startswith('vkCmd'):
                require(name in ('vkCmdBeginRenderPass', 'vkCmdEndRenderPass'), 'unexpected work after acquire')
                out = None
        return ref, out

    def decode(self, records, target):
        self.swap_barrier = None
        seen = 0
        for uid, (start, name, args, result) in enumerate(self.calls(), _SOURCE_DEVICE):
            require(uid < _MAX_SOURCE_RECORDS, 'source record limit')
            require(self.external == (uid in records), f'external data at UID {uid}')
            seen += self.external
            if self.total <= target:
                require(uid < _MAX_REPLAY_RECORDS, 'replay record limit')
                require(result in (None, 0), f'{name} result {result}')
                self.offset = start
                data = self._normalize(start, name, args)
                roi = self.total == target
                self.history.observe(name, args, roi)
                ref, out = self._select(name, args, data, target)
                attachment = records.get(uid)
                if self.batches is not None:
                    setup = bool(self.wire_opcode & _SETUP)
                    self.batches.observe(len(self.reference), setup, name, args, self.device, self.queue)
                    self.order.observe(setup, name, args, data)
                self.reference.append((ref, attachment))
                if out is not None:
                    if roi and self.source_start is None and (target or not self.wire_opcode & _SETUP):
                        self.source_start = uid
                        self.split = len(self.reference) - 1
                    if self.source_start is None:
                        if self.init_positions is not None and self.wire_opcode & _SETUP:
                            self.init_positions[uid - _SOURCE_DEVICE] = len(self.init)
                        self.init.append((out, attachment))
                    else:
                        self.roi.append((out, attachment))
            if name == 'vkQueuePresentKHR':
                self.total += 1
            self.swap_barrier = None
        require(seen == len(records), 'unreferenced external attachment')
        require(self.total > target, 'frame exceeds source')
        require(self.source_start is not None and self.swap and not self.pending, 'incomplete frame')
        self.close = [call(20, 'QI', self.device, 0), call(0x9a, 'QQQ', self.device, self.swap, 0),
                      call(12, 'QQ', self.device, 0), call(0x94, 'QQQ', self.instance, self.surface, 0),
                      call(1, 'QQ', self.instance, 0)]


def _write_reference(stream, work, transfer=()):
    """Keep all draws and synchronization, presenting only the selected frame."""
    require(len(stream.reference) + len(transfer) + len(stream.close) <= _MAX_REPLAY_RECORDS,
            'replay record limit')
    calls, updates = work / 'source.calls', work / 'source.data'
    header, _ = full_stream._initialization(b''.join(stream.header()) + stream.reference[0][0])
    with calls.open('xb') as f, updates.open('xb') as g:
        f.write(header)
        for i, (packet, data) in enumerate(stream.reference):
            if i == stream.split and transfer:
                f.writelines(transfer)
            f.write(packet)
            if data is not None:
                g.write(data)
        f.writelines(stream.close)
    return calls, updates


def prepare_last_only(snapshot, work, frames, *, report=None):
    """Normalize a complete window snapshot without a trim-time history readback."""
    from snapshot_cleanup import device_cleanup

    require(1 <= frames <= 1000, 'expected 1 to 1000 frames')
    stream = Stream(snapshot.calls)
    stream.plan_setup()
    stream.decode(snapshot.records, frames - 1)
    require(stream.total == frames, f'expected {frames} frames, found {stream.total}')
    stream.reference, split = stream.order.schedule(stream.reference, stream.batches, stream.queue, _sync)
    stream.close[1:1] = device_cleanup(stream.reference, stream.device)
    if report is not None:
        report['snapshot_setup'] = stream.order.report(stream.reference, split, stream.close)
    return _write_reference(stream, work)


def _reference(stream, work, timeout):
    """Replay the original draws and read back history at the previous present."""
    from trim import ROOT, command, env_for, observe_frame

    history = work / 'history.bin'
    rgba = work / 'source.rgba'
    transfer = stream.history.packets(stream.device, stream.queue, upload=False)
    argv = [ROOT / 'native/mtk-full', *_write_reference(stream, work, transfer)]
    if transfer:
        count = stream.split + 1 + next(j for j, p in enumerate(transfer) if opcode(p) == OPCODES['vkMapMemory'])
        argv.extend(['--dump-mapping', str(count), str(MAPPING), history])
    command(argv, work, observe_frame(env_for(None), rgba, 1), timeout)
    if full.extent(rgba, rgba.with_suffix('.extent'), 1) != stream.extent:
        raise ValueError('reference dimensions differ from swapchain')
    if transfer and history.stat().st_size != stream.history.size:
        raise ValueError('incorrect checkpoint size')
    return rgba, history


def _write(stream, work, output, filename, history):
    raw, updates = work / 'trim.calls', work / 'trim.data'
    names = ['instance_manifest']  # full.write inserts this at UID zero.
    init, roi = list(stream.init), stream.roi
    for packet in stream.history.packets(stream.device, stream.queue, upload=True):
        attachment = None
        if opcode(packet) == OPCODES['MappedWrite']:
            attachment = pack('I', stream.history.size) + history.read_bytes()
        init.append((packet, attachment))
    if stream.order is not None:
        init, roi, stream.setup = stream.order.schedule_trim(
            init, roi, stream.split, stream.init_positions, stream.batches, stream.queue, _sync)
    with raw.open('wb') as f, updates.open('wb') as g:
        def emit(packet, attachment=None):
            if attachment is not None:
                g.write(bytes(-g.tell() % 4))
                g.write(pack('I', len(names)))
                g.write(attachment)
            names.append(_NAMES[opcode(packet)])
            f.write(packet)

        for packet in stream.header():
            emit(packet)
        for packet, attachment in init:
            emit(packet, attachment)
        start = len(names)
        for packet, attachment in roi:
            emit(packet, attachment)
        for packet in stream.close:
            emit(packet)
    full.write(output, raw, data=updates if updates.stat().st_size else None, filename=filename)
    return names, start


def trim(source, work, output, filename, frame, timeout):
    from trim import ROOT, command, compare, env_for

    stream = Stream(source.calls)
    stream.plan_setup(trim=True)
    stream.decode(source.records, frame)
    reference, history = _reference(stream, work, timeout)
    # These two replay inputs can each carry hundreds of MiB of uploads.
    # Retain only the readbacks before building the next temporary copy.
    (work / 'source.calls').unlink()
    (work / 'source.data').unlink()
    names, start = _write(stream, work, output, filename, history)
    (work / 'trim.calls').unlink()
    (work / 'trim.data').unlink()
    if stream.history.size:
        history.unlink()
    check = work / 'output.rgba'
    playback = command([ROOT / 'MTKCarbon', 'play', '--profile', 'full', '--frames', '1',
                        '-o', check, output], work, env_for(None), timeout)
    report = json.loads(playback.rstrip().splitlines()[-1])
    if (report['width'], report['height']) != stream.extent:
        raise ValueError('output dimensions differ from swapchain')
    digest = compare(reference, 0, check, 1)
    result = dict(backend='MTKCarbon Vulkan snapshot', width=report['width'], height=report['height'],
                  source_frames=stream.total, source_frame_sha256=digest, frame_sha256=digest,
                  checkpoint_bytes=stream.history.size)
    if stream.total > 1:
        basis = ('after MTKCarbon state restoration' if frame else 'first non-setup API packet')
        if stream.setup['hoisted']:
            basis = 'after state restoration and independent snapshot setup'
        regions = trim_regions.vulkan_index(names, start, basis, playback)
        regions['setup'] = stream.setup
        for key in ('init', 'frame_roi', 'teardown'):
            region = regions[key]
            calls = names[region['first_uid']:region['last_uid'] + 1]
            region['queue_wait_idle_count'] = calls.count('vkQueueWaitIdle')
            region['device_wait_idle_count'] = calls.count('vkDeviceWaitIdle')
        if stream.setup['hoisted']:
            frame_roi = regions['frame_roi']
            require(not frame_roi['queue_wait_idle_count'] and not frame_roi['device_wait_idle_count'],
                    'idle wait left in reordered Frame ROI')
        regions['source_roi'] = dict(first_uid=stream.source_start,
                                     last_uid=_SOURCE_DEVICE + len(stream.reference) - 1)
        regions['checkpoint_bytes'] = stream.history.size
        result['regions'] = regions
    return result
