"""Mapped-memory updates in the single-frame Aster Basin V3.1 Carbon profile.

This preserves the base's pipelines, command stream, handles and metadata. It
can only substitute bytes at mapped writes of exactly the same shape.
"""
from pathlib import Path
import struct
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED
import zlib

import bundle
from reader import WHOLE, blocks, fields, u32, u64, command_at

_CALLS = '0.calls.pvrcbn.part'
_DATA = '0.data.pvrcbn.part'
Update = tuple[int, int, bytes, int]  # map ordinal, relative offset, data, submit ordinal


def _read(path):
    try:
        with open(path, 'rb') as source:
            bundle._check_directory(source)
            with ZipFile(source) as archive:
                members = archive.infolist()
                if [m.filename for m in members] != [_CALLS, _DATA]:
                    raise ValueError('expected a single SNL calls/data pair')
                calls, data = members
                if calls.file_size > 16 << 20 or data.file_size > 512 << 20:
                    raise ValueError('SNL calls/data size limit exceeded')
                # Reuse the ZIP safety checks, including ZIP64 local sizes and CRC.
                (entry,) = bundle._parts(archive)
                return (bundle._member(source, archive, *entry),
                        bundle._member(source, archive, data, archive.start_dir))
    except (BadZipFile, OSError, EOFError, NotImplementedError, OverflowError,
            struct.error, zlib.error) as exc:
        raise ValueError(f'cannot read SNL capture: {exc}') from exc


# Sizes include the opcode. These are the observed argument variants in the
# 2026 R2 Linux x86-64 single-frame profile on Mesa lavapipe, not a general
# Vulkan ABI. Walk the records in order, never scan shader or host data for IDs.
_FIXED = {
    0: 152, 1: 20, 5: 888, 7: 492, 9: 36, 10: 76, 11: 652, 12: 20,
    17: 36, 18: 116, 19: 16, 20: 16, 22: 28, 23: 60, 24: 20,
    28: 48, 29: 40, 30: 48, 31: 40, 35: 64, 36: 28, 39: 56,
    47: 76, 48: 28, 51: 28, 54: 124, 55: 28, 57: 116, 58: 28, 60: 28,
    66: 168, 67: 28, 68: 104, 69: 28, 70: 124, 71: 28, 73: 28, 74: 120,
    75: 28, 76: 28, 77: 96, 85: 68, 86: 28, 88: 76, 89: 48, 90: 48,
    91: 16, 92: 20, 93: 24, 94: 60, 95: 52, 103: 68, 104: 32, 105: 68,
    106: 28, 107: 32, 108: 36, 110: 24, 114: 156, 115: 108, 116: 108,
    129: 28, 284: 1448, 501: 12, 0x20000015: 80, 0x20000032: 100,
    0x20000: 49016, 0x20001: 60, 0x20002: 60, 0x20007: 5956,
}


def _step(op, calls, pos):
    if op in _FIXED:
        return _FIXED[op]
    if op == 2:
        return 52 if u64(calls, pos + 20) else 36
    if op == 6:
        return 64 if u64(calls, pos + 20) else 32
    if op == 16:
        return 52 + 268 * u32(calls, pos + 40) if u64(calls, pos + 28) else 44
    if op == 59:  # vkCreateShaderModule
        return 88 + u64(calls, pos + 36)
    if op == 72:  # vkCreateDescriptorSetLayout
        return 84 + 24 * u32(calls, pos + 36)
    if op == 79:  # vkUpdateDescriptorSets with one image or buffer per write
        at = pos + 32
        count = u32(calls, pos + 12)
        if count != u64(calls, pos + 24) or not 1 <= count <= 14:
            raise ValueError('unsupported SNL descriptor count')
        for _ in range(count):
            if u32(calls, at) != 35 or u32(calls, at + 28) != 1:
                raise ValueError('unsupported SNL descriptor write')
            at += 88 if u64(calls, at + 36) else 92
        return at + 12 - pos
    if op == 126:
        return 88 if u32(calls, pos + 24) else 132
    # The observed feature chains and graphics states grouped by attachment count.
    if op == 280:
        return {53: 324, 51: 452}.get(u32(calls, pos + 32), 0)
    if op == 65:
        return {0: 832, 1: 824, 2: 860, 3: 988}.get(u32(calls, pos + 68), 0)
    if op == 494:
        return {0: 160, 1: 160, 2: 224, 3: 352}.get(u32(calls, pos + 60), 0)
    return 0


def _locations(calls, data, commands=None):
    if data[:20] != b'PVRT.SLE\xff\0\1\0\0\x0c\0\0\1\x08\0\0':
        raise ValueError('unsupported SNL data header')
    external = 28
    pos = uid = maps = submits = 0
    allocations, pointers, active = {}, {}, {}
    device = queue = None
    idle = False
    while pos < len(calls):
        op = u32(calls, pos) ^ 0x04000000

        def require(condition):
            if not condition:
                raise ValueError(f'unsupported SNL record #{uid} opcode {op:#x} at {pos:#x}')

        step = _step(op, calls, pos)
        if op == 17:  # vkGetDeviceQueue
            require(device is None)
            device, queue = u64(calls, pos + 4), u64(calls, pos + 28)
            require(device and queue)
        if op in (0x20000015, 22, 23, 24):
            require(u64(calls, pos + 4) == device)
        if op == 0x20000015:  # extended vkAllocateMemory
            handle = u64(calls, pos + 64)
            require(handle and handle not in allocations and not u32(calls, pos + 60))
            allocations[handle] = u64(calls, pos + 32)
        elif op == 22:  # vkFreeMemory
            handle = u64(calls, pos + 12)
            require(handle in allocations and handle not in active)
            del allocations[handle]
        elif op == 23:  # vkMapMemory
            handle, offset, size = struct.unpack_from('<QQQ', calls, pos + 12)
            ptr = u64(calls, pos + 52)
            require(ptr and ptr not in pointers and handle not in active
                    and handle in allocations and not u32(calls, pos + 48))
            remaining = allocations[handle] - offset
            size = remaining if size == WHOLE else size
            require(0 < size <= remaining)
            pointers[ptr] = maps, size
            active[handle] = ptr
            maps += 1
        elif op == 24:  # vkUnmapMemory
            handle = u64(calls, pos + 12)
            require(handle in active)
            del pointers[active.pop(handle)]
        elif op == 18:  # vkQueueSubmit
            require(not idle and u64(calls, pos + 4) == queue and u32(calls, pos + 12) == 1
                    and u32(calls, pos + 32) == 4 and not u32(calls, pos + 112))
            submits += 1
        elif op == 19:  # vkQueueWaitIdle precedes the final readback
            require(u64(calls, pos + 4) == queue and not u32(calls, pos + 12))
            idle = True
        elif op == 0x20003:
            ptr, offset, size = struct.unpack_from('<QQQ', calls, pos + 4)
            require(ptr in pointers)
            index, bound = pointers[ptr]
            large = size == WHOLE
            if large:
                require(u32(data, external) == uid)
                size = u32(data, external + 4)
                begin = external + 8
                external = begin + size
                require(external <= len(data))
                step = 28
            else:
                begin = pos + 28
                step = 28 + size
            require(0 < size and offset + size <= bound and pos + step <= len(calls))
            yield index, offset, submits, large, begin, size
        require(step and step % 4 == 0 and pos + step <= len(calls))
        if commands is not None and op in (106, 107, 108, 110):
            commands.append(command_at(calls, pos))
        pos += step
        uid += 1
    if not idle or pointers or allocations or external != len(data) or (maps, submits) != (78, 33):
        raise ValueError('incomplete SNL profile or unconsumed external data')


def _load(path, commands=None):
    part, data = _read(path)
    _, spans = blocks(part)
    header = fields(part[16:spans[0][0] - 4])
    if fields(header.get(6, b'')).get(1) != data[20:28]:
        raise ValueError('mismatched SNL calls/data thread')
    calls = b''.join(part[s:e] for s, e in spans)
    try:
        locations = list(_locations(calls, data, commands))
    except struct.error as exc:
        raise ValueError('truncated SNL record') from exc
    if len(locations) != 79 or locations[-1][:3] != (77, 0, 33) or locations[-1][-1] != 57600:
        raise ValueError('expected SNL 160x90 mapped data layout')
    return part, spans, calls, data, locations


def extract(path, commands=None) -> list[Update]:
    """Return chronological writes. The final submit ordinal denotes readback."""
    _, _, calls, data, locations = _load(path, commands)
    return [(i, offset, (data if large else calls)[begin:begin + size], submit)
            for i, offset, submit, large, begin, size in locations]


def replace(base, output, updates):
    """Create a new file, keeping the base command stream and data UIDs intact."""
    if Path(output).exists() and Path(base).samefile(output):
        raise ValueError('SNL output must differ from the base')
    part, spans, calls, data, locations = _load(base)
    commands, external = bytearray(calls), bytearray(data)
    for update, location in zip(updates, locations, strict=True):
        i, offset, payload, submit = update
        index, relative, expected, large, begin, size = location
        if not isinstance(payload, bytes) or (i, offset, submit, len(payload)) != (
                index, relative, expected, size):
            raise ValueError(f'update does not match SNL map {index} at submit {expected}')
        target = external if large else commands
        target[begin:begin + size] = payload
    result = bytearray(part)
    pos = 0
    for start, end in spans:
        result[start:end] = commands[pos:pos + end - start]
        pos += end - start
    with ZipFile(output, 'w', ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr(_CALLS, result)
        archive.writestr(_DATA, external)
