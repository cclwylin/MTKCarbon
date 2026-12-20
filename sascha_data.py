"""Index Sascha Vulkan draw, dispatch and trace commands in a matching base.

Operand records are anchored to vkBeginCommandBuffer / vkEndCommandBuffer
pairs. This is a bounded partial index, not a full Vulkan command parser.
"""
from contextlib import contextmanager
from copy import copy
import re
import struct
import zipfile
import zlib

import bundle
from reader import blocks, worker_spans, u32, u64

# Name, operand layout, bytes of unchanged buffer or SBT data, reducible
# operands. Keep in sync with the hooks in native/sascha.cpp.
_OPS = {
    106: ('Draw', 'IIII', 0, (0, 1)),
    107: ('DrawIndexed', 'IIIiI', 0, (0, 1)),
    108: ('DrawIndirect', 'QII', 8, (1,)),
    109: ('DrawIndexedIndirect', 'QII', 8, (1,)),
    110: ('Dispatch', 'III', 0, ()),
    111: ('DispatchIndirect', 'Q', 8, ()),
    410: ('TraceRaysKHR', 'III', 128, ()),
    578: ('DrawMeshTasksEXT', 'III', 0, ()),
}
_PATTERN = re.compile(rb'(?:[\x5a\x5b\x6a-\x6f]\0|\x9a\x01|\x42\x02)\0\x04')
_DATA = re.compile(r'[0-9]+\.data\.pvrcbn\.part')
_SWITCH = re.compile(rb'\x01\0\0\0....(?=.[\x00-\x0f][\0\x02][\x04\x24])', re.S)
_LIMIT = 200_000


def _check_tables(data, offset):
    # Each shader binding table is a non-null pointer token followed by a
    # VkStridedDeviceAddressRegionKHR. Keep all four regions byte-for-byte.
    for i in range(4):
        ptr, address, stride, size = struct.unpack_from('<4Q', data, offset + 32*i)
        if not ptr:
            raise ValueError('missing TraceRaysKHR shader binding table')
        if i and not (address or stride or size):
            continue
        if not address or not stride or size < stride or (not i and size != stride):
            raise ValueError('invalid TraceRaysKHR shader binding table')


def _index(data, first_switch):
    active = set()
    # The recorder prefixes a resumed thread's calls with (1, next UID).
    # Sort runs by UID, retaining byte order for every command in each run.
    markers = iter((m.start(), u32(data, m.start()+4)) for m in _SWITCH.finditer(data)
                   if m.start() % 4 == 0 and u32(data, m.start()+4) >= first_switch)
    following = next(markers, None) if first_switch else None
    uid = 0
    for match in _PATTERN.finditer(data):
        p = match.start()
        if p % 4 or p + 12 > len(data):
            continue
        opcode, cmd = u32(data, p) ^ 0x04000000, u64(data, p + 4)
        if not cmd:
            continue
        if opcode == 90:
            # VkCommandBufferBeginInfo must be non-null and have sType=42.
            if p + 48 <= len(data) and u64(data, p + 12) and u32(data, p + 20) == 42:
                if cmd in active or len(active) >= _LIMIT:
                    raise ValueError(f'invalid command buffer begin at {p:#x}')
                active.add(cmd)
        elif cmd in active:
            if opcode == 91:
                if u32(data, p + 12) != 0:
                    raise ValueError('vkEndCommandBuffer failed')
                active.remove(cmd)
                continue
            name, fmt, skip, reducible = _OPS[opcode]
            if opcode == 410:
                _check_tables(data, p + 12)
            elif skip and not u64(data, p + 12):
                raise ValueError(f'null indirect buffer at {p:#x}')
            offset = p + 12 + skip
            args = struct.unpack_from('<' + fmt, data, offset)
            while following and following[0] < p:
                if following[1] <= uid:
                    raise ValueError('ambiguous thread switch ordering')
                uid = following[1]
                following = next(markers, None)
            yield uid, (name, cmd, *args), offset, fmt, reducible
    if active:
        raise ValueError('unterminated command buffer in Sascha recording')


@contextmanager
def _open(path):
    try:
        with open(path, 'rb') as source:
            # Large data members are copied without materializing their output.
            bundle._check_directory(source, max_archive=8 << 30)
            with zipfile.ZipFile(source) as archive:
                parts, rows, ordinals = {}, [], {}
                first_switch = None
                for i, (entry, boundary) in enumerate(bundle._parts(archive)):
                    part = bundle._member(source, archive, entry, boundary)
                    spans = worker_spans(part) if i else blocks(part)[1]
                    # A block boundary can split even a scalar in a command.
                    data = bytearray().join(memoryview(part)[s:e] for s, e in spans)
                    if i:
                        if u32(data, 0) != 1 or not u32(data, 4):
                            raise ValueError('missing initial worker thread UID')
                        first_switch = min(first_switch or u32(data, 4), u32(data, 4))
                    parts[entry.filename] = part, spans, data
                for _, _, data in parts.values():
                    for uid, row, offset, fmt, reducible in _index(data, first_switch):
                        if len(rows) >= _LIMIT:
                            raise ValueError('too many Sascha commands')
                        rows.append((uid, row, data, offset, fmt, reducible))
                rows.sort(key=lambda item: item[0])
                for i, (_, (name, cmd, *args), data, offset, fmt, reducible) in enumerate(rows):
                    cb = ordinals.setdefault(cmd, len(ordinals))
                    rows[i] = ((name, cb, *args), data, offset, fmt, reducible)
                if not rows:
                    raise ValueError('no supported Sascha draw or dispatch commands')
                yield source, archive, parts, rows
    except (zipfile.BadZipFile, EOFError, NotImplementedError, OSError,
            struct.error, OverflowError, zlib.error) as exc:
        raise ValueError(f'invalid Sascha recording: {exc}') from exc


def extract(path) -> list[tuple]:
    """Return command name, zero-based command-buffer ordinal and integer arguments."""
    with _open(path) as (_, _, _, rows):
        return [row[0] for row in rows]


def _copy_data(source, entry, end, target):
    """Pass through compressed data and its original CRC, without decoding it."""
    if not _DATA.fullmatch(entry.filename) or entry.compress_type not in (0, 8, 93):
        raise ValueError(f'unsupported Carbon member {entry.filename!r}')
    pos = bundle._payload_offset(source, entry, end)
    remainder = end - pos - entry.compress_size
    if remainder not in ((12, 16, 20, 24) if entry.flag_bits & 8 else (0,)):
        raise ValueError('invalid ZIP data member extent')
    # zipfile has no API for precompressed streams. Copy the complete local
    # record, then register its relocated offset for the new central directory.
    record = copy(entry)
    record.header_offset = target.fp.tell()
    source.seek(entry.header_offset)
    left = end - entry.header_offset
    while left:
        chunk = source.read(min(1 << 20, left))
        if not chunk:
            raise ValueError('truncated compressed data member')
        target.fp.write(chunk)
        left -= len(chunk)
    target.filelist.append(record)
    target.NameToInfo[record.filename] = record
    target.start_dir = target.fp.tell()


def _patch(rows, commands):
    for number, (row, command) in enumerate(zip(rows, commands, strict=True)):
        original, data, offset, fmt, reducible = row
        command = tuple(command)
        if (len(command) != len(original) or command[:2] != original[:2]
                or not all(type(a) is int for a in command[1:])):
            raise ValueError(f'Sascha command {number} type, buffer or arity mismatch')
        for i, (before, after) in enumerate(zip(original[2:], command[2:])):
            if before != after and not (i in reducible and 0 <= after <= before):
                raise ValueError(f'Sascha command {number} cannot change operand {i}')
        struct.pack_into('<' + fmt, data, offset, *command[2:])


def replace(base, output, commands):
    """Write a new recording with only permitted draw counts reduced."""
    with _open(base) as (source, archive, parts, rows):
        _patch(rows, commands)
        members = sorted(archive.infolist(), key=lambda item: item.header_offset)
        with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as target:
            for i, entry in enumerate(members):
                if entry.filename not in parts:
                    end = members[i + 1].header_offset if i + 1 < len(members) else archive.start_dir
                    _copy_data(source, entry, end, target)
                    continue
                part, spans, data = parts[entry.filename]
                result = bytearray(part)
                pos = 0
                for start, end in spans:
                    result[start:end] = memoryview(data)[pos:pos + end - start]
                    pos += end - start
                target.writestr(entry.filename, result)
