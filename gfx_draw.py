"""Select submitted Vulkan graphics draw calls within one GFXReconstruct frame.

Wire constants follow GFXReconstruct 0.9.18 framework/format/{format,api_call_id}.h.
The input is a complete one-present recording, typically a state snapshot produced
by the GFXReconstruct capture layer. Keep all resource, synchronization and
render-pass blocks. Omit only complete, unselected draw calls from the stream.
"""

import ctypes
import mmap
import struct
from functools import lru_cache
from pathlib import Path

# Low half of the GFXReconstruct Vulkan call ID. Each indirect, multi-draw or
# mesh-task invocation counts as one API call regardless of GPU-side draw count.
_DRAW = {
    0x106A: 24,
    0x106B: 28,
    0x106C: 32,
    0x106D: 32,  # direct, indexed, indirect
    0x10F9: 48,
    0x10FA: 48,
    0x1103: 48,
    0x1104: 48,  # indirect count KHR, AMD
    0x117C: 48,
    0x117D: 48,
    0x1154: 40,  # core count, byte count EXT
    0x1148: 16,
    0x1149: 32,
    0x114A: 48,  # mesh tasks NV
    0x12AE: 20,
    0x12AF: 32,
    0x12B0: 48,  # mesh tasks EXT
    0x12B2: 20,
    0x12B3: 24,  # cluster HUAWEI
    0x1242: None,
    0x1243: None,  # variable size multi-draw EXT
}
_SUBMIT = {0x1012, 0x1230, 0x1257}
_DESTROY_POOL, _RESET_POOL, _ALLOC, _FREE, _BEGIN, _END, _RESET = range(0x1056, 0x105D)
_EXECUTE, _PRESENT = 0x1088, 0x10AE
_GENERATED = {0x110B, 0x1206}
_INTEREST = (
    _DRAW.keys()
    | _SUBMIT
    | _GENERATED
    | set(range(_DESTROY_POOL, _RESET + 1))
    | {
        _EXECUTE,
        _PRESENT,
    }
)
_MAX_CALL = 16 << 20
_MAX_ITEMS = 1_000_000


@lru_cache(maxsize=1)
def _lz4():
    try:
        decompress = ctypes.CDLL("liblz4.so.1").LZ4_decompress_safe
    except OSError as exc:
        raise ValueError("LZ4 captures require liblz4.so.1") from exc
    decompress.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    decompress.restype = ctypes.c_int
    return decompress


def _blocks(data):
    magic, major, minor, options = struct.unpack_from("<4sIII", data)
    pos = 16 + options * 8
    if magic != b"GFXR" or major or minor or options > 64 or pos > len(data):
        raise ValueError("expected a GFXReconstruct 0.0 file")
    compression = 0
    for key, value in struct.iter_unpack("<II", data[16:pos]):
        if key == 1:
            compression = value
    if compression not in (0, 1):
        raise ValueError("use an uncompressed or LZ4 GFXReconstruct snapshot")

    while pos < len(data):
        size, kind = struct.unpack_from("<QI", data, pos)
        start, pos = pos, pos + 12 + size
        if pos > len(data):
            raise ValueError("truncated GFXReconstruct block")
        if kind in (1, 3, 5, 0x80000003):  # frame marker, metadata, annotation
            continue
        if kind == 2:  # state snapshot markers
            if size != 12:
                raise ValueError("bad GFXReconstruct state marker")
            yield 0, data[start + 12 : pos], (start, pos)
            continue
        if kind not in (4, 0x80000004) or size < (20 if kind >> 31 else 12):
            raise ValueError("unsupported or truncated GFXReconstruct call block")
        call = struct.unpack_from("<I", data, start + 12)[0]
        if not 0x11000 <= call <= 0x112B3:
            raise ValueError(f"unknown Vulkan function ID {call:#x}")
        op = call & 0xFFFF
        if op not in _INTEREST:
            continue
        if size > _MAX_CALL:
            raise ValueError("oversized GFXReconstruct command")
        args = data[start + 24 : pos]  # skip block header, call ID, thread ID
        if kind >> 31:
            n = struct.unpack_from("<Q", args)[0]
            if compression != 1 or not 0 < n <= _MAX_CALL:
                raise ValueError("invalid compressed call")
            buf = ctypes.create_string_buffer(n)
            if _lz4()(args[8:], buf, len(args) - 8, n) != n:
                raise ValueError("invalid LZ4 call data")
            args = buf.raw
        yield op, args, (start, pos)


class _Reader:
    def __init__(self, args):
        self.data = args
        self.pos = 0

    def take(self, fmt):
        result = struct.unpack_from("<" + fmt, self.data, self.pos)[0]
        self.pos += struct.calcsize("<" + fmt)
        return result

    def pointer(self, count, kind=4):
        # PointerAttributes: shape, optional address, then array length and data.
        flags = self.take("I")
        if flags == kind | 1 and count == 0:
            return
        if count > _MAX_ITEMS or flags not in (kind | 0x80, kind | 0xC0):
            raise ValueError("invalid GFXReconstruct pointer")
        if flags & 0x40:
            self.take("Q")
        if kind & 4 and self.take("Q") != count:
            raise ValueError("GFXReconstruct array count mismatch")

    def handles(self, count):
        self.pointer(count)
        return [self.take("Q") for _ in range(count)]

    def structure(self, expected):
        if self.take("I") != expected or self.take("I") != 0x23:
            raise ValueError("unexpected structure type or unsupported pNext chain")

    def success(self):
        if self.take("I") or self.pos != len(self.data):
            raise ValueError("failed or malformed Vulkan command")


def _submit(r, submit2):
    queue, count = r.take("Q"), r.take("I")
    r.pointer(count, 0x24)
    commands = []
    for _ in range(count):
        if submit2:
            r.structure(1000314004)
            r.take("I")  # flags
            for kind in (1000314005, 1000314006, 1000314005):
                n = r.take("I")
                r.pointer(n, 0x24)
                for _ in range(n):
                    r.structure(kind)
                    if kind == 1000314006:
                        commands.append(r.take("Q"))
                        r.take("I")  # deviceMask
                    else:
                        r.take("QQQI")  # semaphore, value, stage mask, device index
        else:
            r.structure(4)
            n = r.take("I")
            r.handles(n)
            r.pointer(n)
            r.pos += n * 4  # wait stage masks
            commands.extend(r.handles(r.take("I")))
            r.handles(r.take("I"))
    r.take("Q")  # fence
    r.success()
    return queue, commands


def _submitted(data):
    # A recording is identified by its command buffer and the offset of its
    # vkBeginCommandBuffer. Reset/re-recording creates a new generation.
    allocated, active, complete = {}, {}, {}
    submitted, setup = [], set()
    snapshot = None
    state_seen = False
    present = False
    draw_queue = None
    for op, args, span in _blocks(data):
        if not op:
            marker, frame = struct.unpack("<IQ", args)
            if marker == 1 and not state_seen and not present and not submitted:
                snapshot, state_seen = frame, True
            elif marker == 2 and snapshot == frame:
                snapshot = None
            else:
                raise ValueError("unexpected state marker order")
            continue
        if op in _GENERATED:
            raise ValueError("device-generated commands cannot be filtered by host call index")
        if op == _PRESENT:
            if present or snapshot is not None or len(args) < 24:
                raise ValueError("expected exactly one presented frame")
            present = True
            continue

        r = _Reader(args)
        if op in _SUBMIT:
            if present:
                raise ValueError("additional queue submission after present")
            queue, handles = _submit(r, op != 0x1012)
            for cb in handles:
                if cb not in complete or allocated[cb][1] != 0:
                    raise ValueError("submission references an incomplete primary buffer")
                _, draws, references = complete[cb]
                for secondary, generation in references:
                    if secondary not in complete or complete[secondary][0] != generation:
                        raise ValueError("secondary command buffer was invalidated")
                if not draws:
                    continue
                if snapshot is not None:
                    setup.update(draws)
                    continue
                if draw_queue is not None and draw_queue != queue:
                    raise ValueError("draw order across multiple queues is ambiguous")
                draw_queue = queue
                if len(submitted) + len(draws) > _MAX_ITEMS:
                    raise ValueError("too many submitted draw calls")
                submitted.extend(draws)
            continue

        cb = r.take("Q")  # device for allocation, free and pool operations
        if op == _ALLOC:
            r.pointer(1, 0x22)
            r.structure(40)
            pool, level = r.take("Q"), r.take("I")
            for handle in r.handles(r.take("I")):
                if not handle or handle in allocated or level not in (0, 1):
                    raise ValueError("invalid command buffer allocation")
                allocated[handle] = (pool, level)
            r.success()
        elif op in (_DESTROY_POOL, _RESET_POOL, _FREE, _RESET):
            if op == _RESET:
                r.take("I")
                r.success()
                affected = [cb]
            else:
                pool = r.take("Q")
                if op == _FREE:
                    affected = r.handles(r.take("I"))
                else:
                    affected = [h for h, (owner, _) in allocated.items() if owner == pool]
                    if op == _RESET_POOL:
                        r.take("I")
                        r.success()
            for handle in affected:
                complete.pop(handle, None)
                active.pop(handle, None)
                if op in (_FREE, _DESTROY_POOL):
                    allocated.pop(handle, None)
        elif op == _BEGIN:
            if cb not in allocated or cb in active or len(args) < 28 or args[-4:] != bytes(4):
                raise ValueError("invalid vkBeginCommandBuffer")
            complete.pop(cb, None)
            active[cb] = (span[0], [], [])
        elif op == _END:
            r.success()
            if cb not in active:
                raise ValueError("unmatched vkEndCommandBuffer")
            complete[cb] = active.pop(cb)
        elif cb not in active:
            raise ValueError("draw or execute outside command buffer recording")
        elif op == _EXECUTE:
            _, draws, refs = active[cb]
            for secondary in r.handles(r.take("I")):
                if allocated[cb][1] or secondary not in complete or allocated[secondary][1] != 1:
                    raise ValueError("unsupported secondary command buffer execution")
                generation, nested, _ = complete[secondary]
                if len(draws) + len(nested) > _MAX_ITEMS:
                    raise ValueError("too many secondary draws")
                draws.extend(nested)
                refs.append((secondary, generation))
            if r.pos != len(args):
                raise ValueError("malformed vkCmdExecuteCommands")
        else:
            expected = _DRAW[op]
            if (expected is None and len(args) < 28) or (
                expected is not None and len(args) != expected
            ):
                raise ValueError("malformed Vulkan draw call")
            active[cb][1].append(span)
    if not present or snapshot is not None:
        raise ValueError("expected a complete single-frame GFXReconstruct trace")
    return submitted, setup


def filter_draws(source: Path, dest: Path, first: int, last: int) -> dict:
    """Write a new file keeping submitted graphics draw calls first..last, zero-based."""
    if type(first) is not int or type(last) is not int or not 0 <= first <= last:
        raise ValueError("expected a non-negative inclusive draw range")
    with (
        Path(source).open("rb") as stream,
        mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data,
    ):
        try:
            draws, setup = _submitted(data)
        except struct.error as exc:
            raise ValueError("truncated GFXReconstruct command") from exc
        if last >= len(draws):
            raise ValueError(f"draw range exceeds {len(draws)} submitted draws")
        kept = set(draws[first : last + 1])
        omitted = set(draws) - kept
        if omitted & setup or any(
            span in kept for i, span in enumerate(draws) if not first <= i <= last
        ):
            raise ValueError("one recording reused by selected and omitted draws")
        # All sizes in this format are block-local. Preserve the original
        # compressed bytes of every other block, including the state snapshot.
        pos = 0
        with Path(dest).open("xb") as output:
            for start, end in [*sorted(omitted), (len(data), len(data))]:
                while pos < start:
                    stop = min(pos + (1 << 20), start)
                    output.write(data[pos:stop])
                    pos = stop
                pos = end
    return {
        "draws": len(draws),
        "first": first,
        "last": last,
        "kept": last - first + 1,
        "removed_blocks": len(omitted),
    }
