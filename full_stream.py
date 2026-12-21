"""Prepare Linux x86-64 PVRT.SLE 0.17 Sascha streams for native replay.

The calls file holds <instance:u64, physicalDevice:u64, apiVersion:u32>
then the recorded stream starting at vkCreateDevice. The companion file
holds external updates as <length:u32, bytes> in command order. No recorded
handle is interpreted as a native pointer here.
"""

from dataclasses import dataclass
from pathlib import Path
import re
import struct
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile
import zlib

import bundle
from reader import blocks, fields, u32, u64, unpack, worker_spans


_DATA_HEADER = b"PVRT.SLE\xff\0\1\0\0\x0c\0\0\1\x08\0\0"
# The normalized writer inlines mapped memory (292 MB in vertexattributes).
_MAX_CALLS = 3585 << 20
_MAX_DATA = 3585 << 20
_MAX_THREADS = 64
_MAX_RUNS = 100000
# A resumed thread has two u32s before its next opcode, 1 and global UID.
_SWITCH = re.compile(rb"\x01\0\0\0....(?=.[\x00-\x02][\0\x02][\x04\x24])", re.S)


def _require(ok, reason):
    if not ok:
        raise ValueError(f"invalid or unsupported Carbon stream: {reason}")


def _string_end(code, pos):
    token = u64(code, pos)
    if not token:
        return pos + 8
    length = u64(code, pos + 8)
    end = pos + 16 + ((length + 3) & ~3)
    _require(end <= len(code), "truncated instance string")
    return end


def _manifest_end(code):
    # Instance version, instance extensions, layer list and per-layer extensions.
    # The size changes when an extra readback layer is enabled.
    if u32(code, 0) != 0x04020007:
        return 0
    _require(u32(code, 4) == 126, "instance version tag")
    pos = 12

    def extensions(p):
        if u32(code, p) == 104:
            count = u64(code, p + 4)
            _require(count <= 4096, "extension count")
            p += 12 + 268 * count
        return p

    pos = extensions(pos)
    if u32(code, pos) == 121:
        count = u64(code, pos + 4)
        _require(count <= 1024, "layer count")
        pos += 12
        for _ in range(count):
            _require(u32(code, pos) == 101, "layer properties")
            pos = extensions(pos + 540)
            _require(u32(code, pos) == 0, "end of layer properties")
            pos += 4
    _require(u32(code, pos) == 0, "end of instance manifest")
    return pos + 4


def _initialization(code):
    # An optional driver manifest precedes vkCreateInstance on 2026 R2/lavapipe.
    start = _manifest_end(code)
    _require(
        u32(code, start) == 0x04000000 and u64(code, start + 4) and u32(code, start + 12) == 1,
        "expected vkCreateInstance",
    )
    pos = start + 24
    if u64(code, start + 16):
        # VkLayerInstanceCreateInfo is recorded as a loader tag.
        _require(u32(code, pos) == 47, "instance extension chain")
        pos += 4
    version = 1 << 22  # Vulkan 1.0 when no application info is supplied.
    application = u64(code, pos + 4)
    pos += 12
    if application:
        _require(unpack(code, pos, "IQ") == (0, 0), "application info")
        pos = _string_end(code, pos + 12) + 4  # application name and version
        pos = _string_end(code, pos) + 4  # engine name and version
        version = u32(code, pos) or version
        _require(1 << 22 <= version < (1 << 22) + (5 << 12), "Vulkan API version")
        pos += 4
    for _ in range(2):  # enabled layer and extension names
        count, token = unpack(code, pos, "IQ")
        pos += 12
        _require(count <= 1024 and (token or not count), "instance name count")
        if token:
            _require(u64(code, pos) == count, "instance name array")
            pos += 8
            for _ in range(count):
                pos = _string_end(code, pos)
    allocator, out, result, instance = unpack(code, pos, "QQIQ")
    _require(not allocator and out and not result and instance, "instance result")
    pos += 28
    tag, owner, count, physical = unpack(code, pos, "IQQQ")
    _require(
        (tag, owner, count) == (0x04020000, instance, 1) and physical, "expected one physical device"
    )
    # Driver capability manifests vary with the API version. Bound the skip
    # and anchor both ends with the exact handles from the checked header.
    end = min(len(code), pos + (1 << 20))
    enum = code.find(struct.pack("<IQ", 0x04000002, instance), pos + 28, end)
    _require(enum >= 0 and enum % 4 == 0, "missing device enumeration")
    if not u64(code, enum + 20):  # optional count-only query
        _require(unpack(code, enum + 28, "II") == (0, 1), "physical device count")
        enum += 36
    _require(
        unpack(code, enum, "IQ") == (0x04000002, instance)
        and unpack(code, enum + 28, "IIQQ") == (0, 1, 1, physical),
        "device enumeration",
    )
    device = code.find(struct.pack("<IQ", 0x0400000B, physical), enum + 52, end)
    _require(
        device >= 0 and device % 4 == 0 and u64(code, device + 12) and u32(code, device + 20) == 3,
        "missing vkCreateDevice",
    )
    return struct.pack("<QQI", instance, physical, version), device


def _calls(part, primary, *, gles=False):
    spans = blocks(part, gles=gles)[1] if primary else worker_spans(part, gles=gles)
    header = fields(part[16 : spans[0][0] - 4])
    if primary:
        header = fields(header.get(6, b""))
    tid = header.get(1, b"")
    _require(len(tid) == 8, "thread ID")
    chunks = []
    for a, b in spans:
        chunks.append(memoryview(part)[a:b])
        if (b - a) % 4:  # Validated split GLES scalar, see reader._split_gles_boolean.
            chunks.append(bytes(3))
    return tid, b"".join(chunks)


def _runs(threads, device):
    if len(threads) == 1:
        yield memoryview(threads[0])[device:]
        return
    first = min(u32(code, 4) for code in threads[1:])
    _require(first, "worker initial UID")
    runs = {}
    for i, code in enumerate(threads):
        start = device if not i else 8
        uid = u32(code, 4) if i else 0
        _require(not i or (u32(code, 0) == 1 and _SWITCH.match(code)), "worker prefix")
        for marker in _SWITCH.finditer(code, start):
            p = marker.start()
            next_uid = u32(code, p + 4)
            # Ignore coincidental small values in structure tails. Only the
            # transition into a worker can start an interleaved run.
            if p % 4 or next_uid < first:
                continue
            _require(
                uid < next_uid and uid not in runs and start < p and len(runs) < _MAX_RUNS,
                "ambiguous worker switch",
            )
            runs[uid] = memoryview(code)[start:p]
            uid, start = next_uid, p + 8
        _require(uid not in runs and start < len(code), "duplicate worker UID")
        runs[uid] = memoryview(code)[start:]
    for key in sorted(runs):
        yield runs[key]


def _external(data, thread, records, *, owners=None, thread_index=None):
    _require(data[:20] == _DATA_HEADER and data[20:28] == thread, "data part thread")
    pos = 28
    previous = -1
    while pos < len(data):
        # Carbon aligns the next UID, not the payload or the end of the part.
        # Keep this padding out of the length-prefixed native replay stream.
        aligned = (pos + 3) & ~3
        _require(aligned + 8 <= len(data), "truncated external write header")
        _require(not any(data[pos:aligned]), "external write padding")
        pos = aligned
        uid, size = unpack(data, pos, "II")
        end = pos + 8 + size
        _require(
            uid > previous and uid not in records and len(records) < _MAX_RUNS, "external write UID"
        )
        _require(size and end <= len(data), "truncated external write")
        records[uid] = memoryview(data)[pos + 4 : end]
        if owners is not None:
            owners[uid] = thread_index
        previous, pos = uid, end


def _read(trace, *, external_threads=None, gles=False):
    with open(trace, "rb") as source:
        if source.read(8) == b"PVRT.SLE":
            # read(n) can reserve n bytes even for a small raw calls part.
            size = source.seek(0, 2)
            _require(size <= _MAX_CALLS, "raw part limit")
            source.seek(0)
            part = source.read(size + 1)
            _require(len(part) == size, "raw part size changed")
            return [_calls(part, True, gles=gles)[1]], {}
        bundle._check_directory(source, max_archive=4 << 30)
        with ZipFile(source) as archive:
            # Validate all names, boundaries, flags and aggregate calls size.
            calls = list(bundle._parts(archive, max_calls=_MAX_CALLS))
            _require(len(calls) <= _MAX_THREADS, "thread limit")
            threads, ids, records = [], [], {}
            for i, (member, boundary) in enumerate(calls):
                _require(member.filename == f"{i}.calls.pvrcbn.part", "calls part numbering")
                part = bundle._member(source, archive, member, boundary)
                tid, code = _calls(part, i == 0, gles=gles)
                _require(tid not in ids, "duplicate thread")
                threads.append(code)
                ids.append(tid)
            total = 0
            members = sorted(archive.infolist(), key=lambda m: m.header_offset)
            for i, entry in enumerate(members):
                if bundle._CALLS.fullmatch(entry.filename):
                    continue
                match = re.fullmatch(r"(0|[1-9][0-9]*)\.data\.pvrcbn\.part", entry.filename)
                _require(match and int(match[1]) < len(ids), "unmatched data member")
                total += entry.file_size
                _require(total <= _MAX_DATA and total + sum(len(t) for t in threads) <= _MAX_CALLS, "data size exceeds 3.5 GiB")
                end = members[i + 1].header_offset if i + 1 < len(members) else archive.start_dir
                data = bundle._member(source, archive, entry, end)
                owner = int(match[1])
                _external(data, ids[owner], records, owners=external_threads, thread_index=owner)
            return threads, records


@dataclass
class WindowSnapshot:
    calls: bytes
    records: dict[int, memoryview]


def prepare(trace: Path, work: Path, *, detect_gles=False, detect_snapshot=False
            ) -> tuple[Path, Path] | WindowSnapshot | None:
    """Prepare native files or return a specialized input to the trim dispatcher."""
    try:
        threads, records = _read(trace)
        _require(threads and len(threads[0]) >= 4, "no API calls")
        if detect_gles and threads[0][3] in (1, 2):
            return None
        if detect_snapshot and threads[0].startswith(struct.pack("<III", 5, 1, 0x30006)):
            _require(len(threads) == 1, "multi-threaded window snapshot")
            return WindowSnapshot(threads[0], records)
        header, device = _initialization(threads[0])
        runs = list(_runs(threads, device))
        work = Path(work)
        work.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=work, prefix="calls-", delete=False) as calls:
            calls.write(header)
            for run in runs:
                calls.write(run)
        with NamedTemporaryFile(dir=work, prefix="data-", delete=False) as data:
            for uid in sorted(records):
                data.write(records[uid])
        return Path(calls.name), Path(data.name)
    except (
        BadZipFile,
        EOFError,
        NotImplementedError,
        OSError,
        OverflowError,
        struct.error,
        zlib.error,
    ) as exc:
        raise ValueError(f"cannot prepare {trace}: {exc}") from exc
