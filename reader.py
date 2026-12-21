"""Read PVRT.SLE metadata, walk the supported transfer suffix, index common opcodes."""
import struct
import re

WHOLE = 2**64 - 1


def fields(data):
    result = {}
    pos = 0
    while pos + 4 <= len(data):
        key = data[pos]
        length = int.from_bytes(data[pos+1:pos+4], 'little')
        pos += 4
        if pos + length > len(data) or key in result:
            raise ValueError('invalid metadata field')
        result[key] = data[pos:pos+length]
        pos += length
    if any(data[pos:]):
        raise ValueError('bad metadata padding')
    return result


def _split_gles_boolean(part, start, size):
    # 0.17 flushes a 2 MiB block after the GLboolean itself, omitting
    # its three alignment bytes. Only accept known command boundaries.
    end = start + size
    if size != (2 << 20) - 3 or end + 24 > len(part) or u32(part, end) < 20:
        return False
    # glVertexAttribPointer normalized, followed by stride and pointer.
    if u32(part, end - 17) == 0x0200008C and part[end - 1] in (0, 1):
        return True
    # Successful glUnmapBuffer of a read-only transform feedback mapping,
    # followed by glBindTransformFeedback in the next block.
    return (unpack(part, end - 25, 'IIQQB') == (0x02000311, 0x8C8E, 0, 0, 1)
            and unpack(part, end + 4, 'II') == (0x02000093, 0x8E22))


def blocks(part, *, gles=False):
    if len(part) < 16 or part[:13] != b'PVRT.SLE\xff\0\1\0\1':
        raise ValueError('expected a Linux x86-64 PVRT.SLE 0.17 part')
    pos = 16 + int.from_bytes(part[13:16], 'little')
    if pos > len(part) or pos % 4:
        raise ValueError('invalid metadata length')
    top = fields(part[16:pos])
    build = fields(top.get(1, b''))
    proc = fields(top.get(7, b''))
    def string(group, n):
        return group.get(n, b'').decode('utf-8', 'replace')
    meta = dict(version=string(build, 2), build=string(build, 1), process=string(proc, 1))
    if meta['version'] != '0.17':
        raise ValueError(f"unsupported PVRT.SLE version {meta['version']!r}")
    spans = []
    while pos < len(part):
        size = int.from_bytes(part[pos:pos+4], 'little')
        pos += 4
        if (not size or pos + size > len(part)
                or (size % 4 and not (gles and _split_gles_boolean(part, pos, size)))):
            raise ValueError('invalid or truncated calls block')
        spans.append((pos, pos + size))
        if len(spans) > 65536:
            raise ValueError('too many calls blocks')
        pos += size
    if not spans:
        raise ValueError('missing calls block')
    return meta, spans


def worker_spans(part, *, gles=False):
    # Secondary thread parts have tag 2 (thread ID and name), not a global
    # version. Only accept them alongside a checked tag 1 primary stream.
    if part[:13] != b'PVRT.SLE\xff\x00\x01\x00\x02':
        raise ValueError('invalid worker thread header')
    pos = 16 + (u32(part, 12) >> 8)
    if pos % 4 or pos > len(part) or len(fields(part[16:pos]).get(1, b'')) != 8:
        raise ValueError('invalid worker thread metadata')
    spans = []
    while pos < len(part):
        size = u32(part, pos)
        pos += 4
        if not size or pos + size > len(part) or len(spans) >= 65536:
            raise ValueError('invalid worker thread block')
        if size % 4 and not (gles and _split_gles_boolean(part, pos, size)):
            raise ValueError('invalid worker thread block')
        spans.append((pos, pos + size))
        pos += size
    return spans


def unpack(data, offset, fmt):
    try:
        return struct.unpack_from('<' + fmt, data, offset)
    except struct.error as exc:
        raise ValueError(f'truncated data at 0x{offset:x}') from exc


def u32(data, pos):
    return unpack(data, pos, 'I')[0]


def u64(data, pos):
    return unpack(data, pos, 'Q')[0]


def transfers(part):
    """Walk the bounded transfer grammar from the first device queue to EOF.

    Initialization differs substantially between dEQP versions. Skip it once,
    never resync inside the transfer stream. Only allow a single queue and
    one VkSubmitInfo per submission, without wait/signal semaphores.
    """
    meta, spans = blocks(part)
    if len(spans) != 1:
        raise ValueError('transfer player requires a single block')
    start, end = spans[0]
    pos = part.find(b'\x11\0\0\x04', start)
    if pos < 0 or pos % 4 or pos + 36 > end:
        raise ValueError('missing aligned vkGetDeviceQueue')
    device = u64(part, pos+4)
    queue = u64(part, pos+28)
    if not device or not queue:
        raise ValueError('invalid device or queue')
    sizes, bindings, mappings, recorded = {}, {}, {}, {}
    active = None
    recording_started = False
    batches, pending = [], []
    complete = False
    count = 0
    while pos < end:
        code = u32(part, pos)
        op = code ^ 0x04000000
        def i(n):
            return u32(part, pos+n)
        def q(n):
            return u64(part, pos+n)
        def require(ok):
            if not ok:
                raise ValueError(f'unsupported or invalid record 0x{code:08x} at 0x{pos:x}')
        count += 1
        require(count <= 500000 and not complete)
        if op == 17:  # GetDeviceQueue
            require(q(4) == device and q(28) == queue)
            step = 36
        elif op == 0x20000032:  # CreateBuffer
            # With zero queue families, a non-null pQueueFamilyIndices
            # serializes an additional 64-bit zero array length.
            require(q(4) == device and i(20) == 12 and not q(24) and not i(52))
            extra = 8 if q(56) else 0
            require(not extra or not q(64))
            handle = q(84 + extra)
            require(not i(80 + extra) and handle and handle not in sizes)
            sizes[handle] = q(36)
            step = 100 + extra
        elif op == 51:  # DestroyBuffer
            # dEQP replaces temporary buffers before any writes or command
            # recording. Release only these unused handles for safe reuse.
            if not recording_started and not pending:
                require(q(4) == device and q(12) in sizes)
                del sizes[q(12)]
                bindings.pop(q(12), None)
            step = 28
        elif op == 0x20000015:  # AllocateMemory, optional VkMemoryDedicatedAllocateInfo
            step = 80
            if q(24):
                require(i(32) == 1000127001 and not q(36))
                step += 28
            require(i(20) == 5 and not i(step-20))
        elif op == 29:  # BindBufferMemory
            require(q(12) in sizes and not i(36))
            bindings[q(12)] = (q(20), q(28))
            step = 40
        elif op == 23:  # MapMemory
            require(not i(48) and q(52))
            mappings[q(52)] = (q(12), q(20), q(28))
            step = 60
        elif op == 24:
            mappings = {ptr: v for ptr, v in mappings.items() if v[0] != q(12)}
            step = 20
        elif op == 0x20003:  # captured write relative to the mapped pointer
            require(q(4) in mappings)
            mem, base, length = mappings[q(4)]
            offset, n = q(12), q(20)
            require(0 < n <= 64 << 20 and offset+n <= length and pos+28+n <= end)
            absolute = base + offset
            targets = [(h, absolute-b) for h, (m, b) in bindings.items()
                       if m == mem and b <= absolute and absolute+n <= b+sizes[h]]
            require(len(targets) == 1)
            h, delta = targets[0]
            for j in range(0, n, 65536):
                chunk = min(n-j, 65536)
                pending.append(('host', h, delta+j, chunk, part[pos+28+j:pos+28+j+chunk]))
            step = 28 + ((n+3) & ~3)
        elif op == 88:  # AllocateCommandBuffers
            require(i(20) == 40 and not q(24) and i(44) == 1 and not i(56) and q(60) == 1)
            recorded[q(68)] = None
            step = 76
        elif op == 90:
            require(active is None and q(4) in recorded and i(20) == 42 and not q(24)
                    and not q(36) and not i(44))
            recording_started = True
            active = q(4)
            recorded[active] = []
            step = 48
        elif op == 91:
            require(active == q(4) and not i(12))
            active = None
            step = 16
        elif op in (112, 117, 118, 126):
            require(active == q(4))
            cmds = recorded[active]
            if op == 118:
                h, offset, n, value = unpack(part, pos+12, 'QQQI')
                require(h in sizes)
                if n == WHOLE:
                    n = (sizes[h] - offset) & ~3
                cmds.append(('fill', h, offset, n, value))
                step = 40
            elif op == 117:
                h, offset, n, ptr, length = unpack(part, pos+12, 'QQQQQ')
                require(ptr and length == n and 0 < n <= 65536)
                cmds.append(('update', h, offset, n, part[pos+52:pos+52+n]))
                step = 52 + n
            elif op == 112:
                require(0 < i(28) == q(40) <= 65536 and q(32))
                for j in range(i(28)):
                    cmds.append(('copy', q(12), q(20), *unpack(part, pos+48+j*24, 'QQQ')))
                step = 48 + i(28)*24
            else:  # one memory or one buffer barrier, no extension chains
                if i(24) == 1:
                    require(q(36) == 1 and i(44) == 46 and not q(48) and not i(64) and not i(76))
                    step = 88
                else:
                    require(not i(24) and i(36) == 1 and q(48) == 1 and i(56) == 44
                            and not q(60) and not i(108))
                    step = 120
        elif op == 18:
            require(q(4) == queue and i(12) == 1 and q(24) == 1 and i(32) == 4
                    and not q(36) and not i(44) and i(64) == 1 and q(76) == 1
                    and not i(92) and not i(112))
            cmd = q(84)
            require(cmd != active and recorded.get(cmd) is not None)
            pending.extend(recorded[cmd])
            batches.append(pending)
            pending = []
            step = 116
        elif op == 1:
            complete = True
            step = 20
        else:
            # Fixed-size records accepted in this profile. Arrays below have one member.
            lengths = {7:492, 19:16, 22:28, 25:72, 26:72, 28:48, 35:64, 36:28,
                       39:56, 85:68, 86:28, 89:48, 12:20, 0x20002:60}
            require(op in lengths)
            step = lengths[op]
            if op in (25, 26, 39):
                require(i(12) == 1 and q(24) == 1)
            if op == 89:
                require(i(20) == 1 and q(32) == 1)
        require(pos + step <= end)
        pos += step
    if pending or active is not None or not complete:
        raise ValueError('incomplete transfer sequence')
    return sizes, batches


# Partial index for inspection ONLY. Never feed signature matches to the transfer player.
SIMPLE = {
    106: ('Draw', 'IIII', 'vertexCount instanceCount firstVertex firstInstance'),
    107: ('DrawIndexed', 'IIIiI', 'indexCount instanceCount firstIndex vertexOffset firstInstance'),
    108: ('DrawIndirect', 'QQII', 'buffer offset drawCount stride'),
    109: ('DrawIndexedIndirect', 'QQII', 'buffer offset drawCount stride'),
    110: ('Dispatch', 'III', 'groupCountX groupCountY groupCountZ'),
    111: ('DispatchIndirect', 'QQ', 'buffer offset'),
    410: ('TraceRaysKHR', '128xIII', 'width height depth'),
    578: ('DrawMeshTasksEXT', 'III', 'groupCountX groupCountY groupCountZ'),
    112: ('CopyBuffer', 'QQI', 'srcBuffer dstBuffer regionCount'),
    117: ('UpdateBuffer', 'QQQ', 'dstBuffer dstOffset dataSize'),
    118: ('FillBuffer', 'QQQI', 'dstBuffer dstOffset size data'),
    119: ('ClearColorImage', 'QIQ4f', 'image imageLayout pointer r g b a'),
}


def command_at(part, p):
    """Decode one supported command at a previously located opcode."""
    op = u32(part, p) ^ 0x04000000
    name, fmt, keys = SIMPLE[op]
    args = dict(zip(keys.split(), unpack(part, p+12, fmt)))
    args.pop('pointer', None)
    return dict(name='vkCmd'+name, offset=p, commandBuffer=u64(part, p+4), args=args)


def index(part, *, allow_worker=False):
    if allow_worker and part[12:13] == b'\x02':
        spans = worker_spans(part)
        meta = {'worker': True}
    else:
        meta, spans = blocks(part)
    hits = []
    pattern = re.compile(rb'(?:[\x5a\x5b\x6a-\x70\x75-\x77]\0|\x9a\x01|\x42\x02)\0\x04')
    opened = set()
    for start, end in spans:
        for match in pattern.finditer(part, start, end):
            p = match.start()
            if p % 4 or p+12 > end:
                continue
            op, cmd = u32(part, p) ^ 0x04000000, u64(part, p+4)
            if op == 90 and p+24 <= end and u32(part, p+20) == 42:
                opened.add(cmd)
            elif op == 91:
                opened.discard(cmd)
            elif op in SIMPLE and cmd in opened:
                if p+12+struct.calcsize('<'+SIMPLE[op][1]) > end:
                    continue
                hits.append(command_at(part, p))
                if len(hits) > 100000:
                    raise ValueError('too many indexed calls')
    return dict(**meta, blocks=len(spans), candidates=hits)


def compact_profile(part):
    """Select a candidate decoder. It must still validate the full payload."""
    from collections import Counter

    counts = Counter(c["name"] for c in index(part)["candidates"])
    return (
        "renderheadless"
        if counts["vkCmdDrawIndexed"] == 3
        else "triangle"
        if counts["vkCmdDrawIndexed"]
        else "compute"
        if counts["vkCmdDispatch"]
        else "clear"
        if counts["vkCmdClearColorImage"]
        else "transfer"
    )
