"""One submission for last-frame readback of the single-queue Helios HD stream.

Generate temporary native replay packets only. Keep each build, camera push and
ray launch. Retire transfer resources after completion and put the changing
instance data in the command stream instead of racing the host mapping.
"""

from struct import pack_into

import full_stream
from ray_stream import Stream, require, _BUILD, _TRACE, _WRITE
from reader import u32, u64, unpack
from writer import PTR, call


_TRANSFER, _BUILD_STAGE, _RT_STAGE = 0x1000, 0x2000000, 0x200000
_WRITE_TRANSFER, _READ_SHADER, _READ_AS, _WRITE_AS = 0x1000, 0x20, 0x200000, 0x400000
_UPLOAD = ('vkCreateBuffer', 'buffer_requirements', 'vkGetBufferMemoryRequirements',
           'vkAllocateMemory', 'vkBindBufferMemory', 'vkMapMemory', 'vkGetBufferDeviceAddress',
           'vkResetCommandPool', 'vkBeginCommandBuffer', 'vkCmdCopyBuffer', 'vkCmdPipelineBarrier',
           'vkEndCommandBuffer', _WRITE, 'vkQueueSubmit', 'vkDeviceWaitIdle',
           'vkUnmapMemory', 'vkDestroyBuffer', 'vkFreeMemory')


def _barrier(cmd, src, dst, writes, reads):
    return call(126, 'QIIIIQQIQIIIQIQ', cmd, src, dst, 0, 1, PTR, 1,
                46, 0, writes, reads, 0, 0, 0, 0)


def _uploads(s, replace, release):
    # The next allocation can reuse the capture's staging handles. Give each
    # staging pair a private token until the final queue wait has completed.
    copies = [i for i in range(s.device, s.start) if s.names[i] == 'vkCmdCopyBuffer']
    require(len(copies) == 4, 'expected four staging copies')
    for k, i in enumerate(copies):
        base = i - 9
        require(tuple(s.names[base:base + len(_UPLOAD)]) == _UPLOAD, 'staging lifetime')
        buf = u64(s.packet(base), 84)
        mem = u64(s.packet(base + 3), 84)
        size = u64(s.packet(base), 36)
        require(u32(s.packet(base), 44) == 0x20001 and u64(s.packet(i), 20) != buf
                and unpack(s.packet(i), 48, 'QQQ') == (0, 0, size)
                and unpack(s.packet(base + 5), 20, 'QQ') == (0, size)
                and u64(s.packet(base + 5), 52) == u64(s.packet(i + 3), 4),
                'expected mapped transfer source')
        # (packet relative to _UPLOAD, byte offset of the buffer or memory token)
        for token, new, fields in (
            (buf, 0x7FF0000000000000 + 2*k, ((0, 84), (1, 12), (2, 12), (4, 12), (9, 12), (16, 12))),
            (mem, 0x7FF0000000000001 + 2*k, ((3, 84), (4, 20), (5, 12), (15, 12), (17, 12))),
        ):
            require(new.to_bytes(8, 'little') not in s.code, 'reserved staging token')
            for index, offset in fields:
                uid = base + index
                require(u64(s.packet(uid), offset) == token, 'staging handle mismatch')
                record = replace.setdefault(uid, bytearray(s.packet(uid)))
                pack_into('<Q', record, offset, new)
        # The temporary is referenced only by handle in the copy. Its numeric
        # device address can be reused by later buffers, so do not register it.
        require(u64(s.packet(base + 6), 32) == buf, 'staging address query')
        replace[base + 6] = b''
        for uid in (i + 7, i + 8):
            release.append(replace[uid])
            replace[uid] = b''
    return copies


def _instances(s, replace):
    initial = max(i for i in range(s.start) if s.names[i] == _BUILD)
    address = u64(s.packet(initial), 124)
    # Resolve the device address and host mapping through the same binding.
    mapping = u64(s.packet(initial + 3), 4)
    size = u64(s.packet(initial + 3), 20)
    require(0 < size <= 65536 and size % 4 == 0, 'instance update size')
    for i in range(initial - 1, s.device, -1):
        if s.names[i] == 'vkGetBufferDeviceAddress' and u64(s.packet(i), 40) == address:
            break
    else:
        raise ValueError('missing instance buffer address')
    require(tuple(s.names[i-6:i]) == _UPLOAD[:6], 'instance allocation')
    buf = u64(s.packet(i), 32)
    create = bytearray(s.packet(i-6))
    require(u64(create, 84) == buf and u64(create, 36) == size
            and u32(create, 44) == 0xA0000 and u64(s.packet(i-1), 52) == mapping
            and unpack(s.packet(i-2), 12, 'QQQ') == (buf, u64(s.packet(i-1), 12), 0),
            'instance buffer binding')
    # Preserve build-input and device-address usage. Add TRANSFER_DST for
    # vkCmdUpdateBuffer on the supported lavapipe memory layout.
    pack_into('<I', create, 44, u32(create, 44) | 2)
    replace[i-6] = create
    return buf, size


def _dependency(s, uid, src, dst, writes, reads):
    p = s.packet(uid)
    require(s.names[uid] == 'vkCmdPipelineBarrier'
            and unpack(p, 12, 'III') == (src, dst, 0)
            and unpack(p, 44, 'IQII') == (46, 0, writes, reads), 'unexpected pipeline dependency')


def _join(s, copies, replace):
    """Retain the first reset/begin and the last end/submit/wait only."""
    names = s.names
    require(names.count('vkCreateCommandPool') == 1, 'one command pool required')
    alloc = s.packet(names.index('vkAllocateCommandBuffers'))
    cmd, pool = u64(alloc, 68), u64(alloc, 32)
    device = u64(alloc, 4)
    require(u32(alloc, 40) == 0 and u64(s.packet(names.index('vkCreateCommandPool')), 60) == pool,
            'expected a primary command buffer from the setup pool')
    queue = u64(s.packet(names.index('vkGetDeviceQueue')), 28)
    end = s.bounds[-1]
    starts = [i for i in range(s.device, end) if names[i] == 'vkResetCommandPool']
    require(starts and starts[0] == copies[0] - 2 and len(starts) == names.count('vkQueueSubmit')
            == names.count('vkEndCommandBuffer') == names.count('vkBeginCommandBuffer')
            == len(copies) + names.count(_TRACE) + names.count(_BUILD), 'command buffer boundaries')
    require(not any(n.startswith(('vkDestroy', 'vkFree')) and i not in replace
                    for i, n in enumerate(names[:end])), 'unexpected resource retirement')
    require(names.count('vkUpdateDescriptorSets') == 1
            and names.count(_WRITE) == len(copies) + 2 + names[s.start:].count(_BUILD),
            'unexpected host updates')
    # Only the four initial copies and AS builds may occur before the frame loop.
    require(names[:s.start].count('vkDeviceWaitIdle') == len(copies) + names[:s.start].count(_BUILD),
            'unexpected setup waits')
    for a in starts:
        require(unpack(s.packet(a), 4, 'QQII') == (device, pool, 0, 0)
                and names[a+1] == 'vkBeginCommandBuffer' and u64(s.packet(a+1), 4) == cmd
                and unpack(s.packet(a+1), 20, 'IQIQI') == (42, 0, 1, 0, 0),
                'expected the same primary with one-time submit and no inheritance')
        if a != starts[0]:
            replace[a] = replace[a+1] = b''
        if a < s.start:
            require(names[a+2] in ('vkCmdCopyBuffer', _BUILD)
                    and names[a+4] == 'vkEndCommandBuffer', 'unrecognized setup commands')
    for i in range(s.device, end + 1):
        name = names[i]
        p = s.packet(i)
        if name.startswith('vkCmd') or name == 'vkEndCommandBuffer':
            require(u64(p, 4) == cmd, 'command buffer mismatch')
        if name == 'vkEndCommandBuffer':
            require(u32(p, 12) == 0, 'failed command buffer recording')
        if name == 'vkDeviceWaitIdle':
            require(unpack(p, 4, 'QI') == (device, 0), 'unexpected device wait')
        if name == 'vkQueueSubmit':
            stop = i-2 if names[i-1] == _WRITE else i-1
            require(names[stop] == 'vkEndCommandBuffer' and u64(p, 4) == queue
                    and unpack(p, 32, 'IQ') == (4, 0) and u64(p, 84) == cmd
                    and not u64(p, 104) and not u32(p, 112)
                    and names[i+1] in ('vkDeviceWaitIdle', 'vkQueueWaitIdle'),
                    'unrecognized submission')
            if i != end-2:
                replace[stop] = replace[i] = replace[i+1] = b''
        if name == _BUILD:
            _dependency(s, i+1, _BUILD_STAGE, _BUILD_STAGE | _RT_STAGE, _WRITE_AS, _READ_AS | _WRITE_AS)
    for i in copies:
        _dependency(s, i+1, _TRANSFER, _BUILD_STAGE | _RT_STAGE, _WRITE_TRANSFER, _READ_SHADER | _READ_AS)
    return cmd


def packets(s):
    """Yield the checked native stream without changing any source packets."""
    replace, release = {}, []
    copies = _uploads(s, replace, release)
    cmd = _join(s, copies, replace)
    buf, size = _instances(s, replace)
    end = s.bounds[-1]
    for i in range(s.device, end):
        if s.names[i] == _BUILD and i >= s.start:
            # Previous ray reads the TLAS. The previous build reads the instance
            # buffer and shares scratch with the next build. Order all three.
            data = s.packet(i+3)[28:]
            require(len(data) == size, 'incomplete instance update')
            replace[i+3] = b''
            yield _barrier(cmd, _RT_STAGE | _BUILD_STAGE, _TRANSFER | _BUILD_STAGE,
                           _WRITE_AS, _WRITE_TRANSFER | _READ_AS | _WRITE_AS)
            # Native vkCmdUpdateBuffer relocates the embedded BLAS addresses
            # just like a mapped upload, once per command.
            yield call(117, 'QQQQQQ', cmd, buf, 0, size, PTR, size) + bytes(data)
            yield _barrier(cmd, _TRANSFER, _BUILD_STAGE, _WRITE_TRANSFER, _READ_SHADER | _READ_AS)
        if s.names[i] == _TRACE:
            _dependency(s, i-4, _RT_STAGE | _TRANSFER, _RT_STAGE, 0x40, 0x60)
            _dependency(s, i+1, _RT_STAGE, _TRANSFER, 0x40, 0x800)
            _dependency(s, i+4, _TRANSFER, 0x4000, _WRITE_TRANSFER, 0x2000)
            if i < s.bounds[-2]:
                # Drop the two unobserved plane copies and their barriers.
                # The next launch keeps its shader-write to shader-read/write barrier.
                for j in range(i+1, i+5):
                    replace[j] = b''
        packet = replace.get(i, s.packet(i))
        if packet:
            yield packet
    yield from release
    # Our one queue is idle and the host has consumed both final planes.
    for i in range(end+1, len(s.names)):
        yield s.packet(i)


def prepare_last_only(path, work, frames):
    s = Stream(path, allow_single=True)
    require(len(s.bounds)-1 == frames, 'expected frame count differs from RT launches')
    calls, data = work/'last.calls', work/'last.data'
    header, _ = full_stream._initialization(s.code)
    with calls.open('xb') as f:
        f.write(header)
        f.writelines(packets(s))
    with data.open('xb') as f:
        for uid in sorted(s.records):
            f.write(s.records[uid])
    return calls, data
