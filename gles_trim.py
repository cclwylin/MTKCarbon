"""Single-context GLES trim. Index complete packets during one trusted replay.

Contexts may move between threads. Re-emit packets in decoded order on the
primary thread, assigning new UIDs to associated external data. Every output
is replayed on local EGL before publication.
"""
import ctypes as C
import os
import struct
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import capture_zip
import trim_regions
from bundle import read_parts
from full_stream import _DATA_HEADER
from gles_play import B, DRAW_APIS, P, Player, require
from reader import blocks, fields

_READ = struct.Struct("<7IQ8x")
_NORMAL, _DRAW, _DISPATCH, _READBACK, _SWAP, _CLOSE = range(6)
_COPY_READ = 0x8F36
_GPU_WRITABLE = (0x8C8E, 0x90D2, 0x92C0)  # feedback, shader storage, atomic counter
_DISPATCH_APIS = {0xFC: "glDispatchCompute", 0xFD: "glDispatchComputeIndirect"}
_WORK_APIS = DRAW_APIS | _DISPATCH_APIS
_ANY_SAMPLES_PASSED = 0x8C2F
_QUERY_RESULT = 0x8866


def _empty_occlusion_results(packets, start, finish):
    """Find positive results of queries made empty by dropping prefix draws.

    An application may read a result several frames after ending its query.
    Track the most recent use of each name through the selected frame. Never
    change availability, other query types or results of retained draws.
    """
    empty = set()
    active = None
    changed = set()
    for uid, (data, a, b, kind) in enumerate(packets):
        if uid > finish:
            break
        if kind == _DRAW:
            if active is not None:
                if uid < start:
                    empty.add(active)
                else:
                    empty.discard(active)
            continue
        op, = struct.unpack_from("<I", data, a)
        if op == 0x0200008E:  # glBeginQuery
            target, name, errors = struct.unpack_from("<IIQ", data, a + 4)
            if not errors:
                empty.discard(name)
                if target == _ANY_SAMPLES_PASSED:
                    active = name
        elif op == 0x020000A8:  # glEndQuery
            target, errors = struct.unpack_from("<IQ", data, a + 4)
            if target == _ANY_SAMPLES_PASSED and not errors:
                active = None
        elif op == 0x0200009F:  # glDeleteQueries can end an active query.
            empty.clear()
            active = None
        elif op == 0x020000BC and b - a == 40:  # glGetQueryObjectuiv, inline GLuint
            name, param, out, errors, count, value = struct.unpack_from("<IIQQQI", data, a + 4)
            if (name in empty and name != active and param == _QUERY_RESULT and out
                    and not errors and count == 1 and value == 1):
                changed.add(uid)
    return changed


def _checkpoint(ctx, targets, budget):
    """Read live GPU-written buffers without changing any indexed bindings."""
    names = sorted(targets & ctx.buffers.keys() & ctx.buffer_sizes.keys())
    size = sum(ctx.buffer_sizes[n] for n in names)
    if not names or size > budget or ctx.mapped or ctx.pack_read:
        return None
    previous = ctx.bindings.get(_COPY_READ, 0)
    bind = ctx.fn("glBindBuffer", "uu")
    if any(targets[n] != 0x8C8E for n in names):
        ctx.fn("glMemoryBarrier", "u")(0x200)  # GL_BUFFER_UPDATE_BARRIER_BIT

    def packet(name):
        return struct.pack("<IIIQ", 0x02000003, _COPY_READ, name, 0)

    calls = bytearray()
    try:
        for name in names:
            length = ctx.buffer_sizes[name]
            bind(_COPY_READ, ctx.buffers[name])
            ptr = ctx.fn("glMapBufferRange", "uqqu", P)(_COPY_READ, 0, length, 1)
            require(ptr, "GLES buffer checkpoint mapping failed")
            try:
                calls.extend(packet(name))
                # glBufferSubData, with an inline array and no recorded errors.
                calls.extend(struct.pack("<IIQQQQ", 0x0200000D, _COPY_READ, 0,
                                         length, 1, length))
                calls.extend(C.string_at(ptr, length))
                calls.extend(bytes((-length % 4) + 8))
            finally:
                require(ctx.fn("glUnmapBuffer", "u", B)(_COPY_READ),
                        "GLES buffer checkpoint invalidated")
    finally:
        bind(_COPY_READ, ctx.buffers.get(previous, 0))
    ctx.check()
    calls.extend(packet(previous))
    return calls, 2 * len(names) + 1, size


def _region(start, stop):
    if start == stop:
        return None
    return {"first_uid": start, "last_uid": stop - 1, "record_count": stop - start}


class FrameIndex(Player):
    """Replay once and retain the packet spans for one or more selections."""

    def __init__(self, source, checkpoint_frames=()):
        super().__init__(source)
        _, part = next(read_parts(source))
        _, spans = blocks(part, gles=True)
        self.header = part[:spans[0][0] - 4]
        self.thread_id = fields(fields(self.header[16:])[6])[1]
        self.attachments = dict(zip(self.s.external_uids, self.s.external))
        self.remaining = len(self.s.external)
        self.packets = []
        self.boundaries = []
        self.bound = 0
        self.context_count = self.surface_count = 0
        self.thread = self.end = 0
        self.checkpoint_frames = set(checkpoint_frames)
        self.checkpoints = {}
        self.budget = 128 << 20
        self.writable = {}

    def _record(self, start, kind):
        s = self.s
        uid = len(self.packets)
        if s.thread != self.thread:
            require(s.uid == uid, "GLES thread switch UID differs from packet count")
            self.thread, self.end = s.thread, start
        require(start == self.end and s.pos > start, "noncontiguous GLES packet")
        self.end = s.pos
        require(self.remaining - len(s.external) == int(uid in self.attachments),
                f"external GLES attachment mismatch at UID {uid}")
        if uid in self.attachments:
            require(s.external_threads[uid] == s.thread,
                    f"wrong GLES attachment thread at UID {uid}")
        self.remaining = len(s.external)
        self.packets.append((s.data, start, s.pos, kind))

    def egl(self, op):
        start = self.s.pos - 4
        super().egl(op)
        if op == 2 and self.contexts:
            self.context_count += 1
        if op == 3:
            self.surface_count += 1
        require(max(self.context_count, self.surface_count) <= 1,
                "multiple GLES contexts or surfaces are unsupported")
        kind = _NORMAL
        if op == 20:
            kind = _SWAP
            self.boundaries.append(len(self.packets))
            next_frame = len(self.boundaries)
            if next_frame in self.checkpoint_frames and self.writable:
                state = _checkpoint(self.ctx, self.writable, self.budget)
                if state:
                    self.checkpoints[next_frame] = state
                    self.budget -= state[2]
        elif op in (6, 7, 21) or (op == 16 and not self.current):
            kind = _CLOSE
        elif op == 16 and self.current and not self.bound:
            self.bound = len(self.packets) + 1
        self._record(start, kind)

    def gl(self, op):
        start = self.s.pos - 4
        self.kind = _NORMAL
        if op == 92:
            require(not self.ctx.bindings.get(0x88EB), "GLES trim does not support pixel pack buffers")
            self.kind = _READBACK
        elif op in _DISPATCH_APIS:
            self.kind = _DISPATCH
        super().gl(op)
        if op in (0x90, 0x91):  # glBindBufferBase / glBindBufferRange
            target, name = struct.unpack_from("<I4xI", self.s.data, start + 4)
            if target in _GPU_WRITABLE and name:
                self.writable[name] = target
        require(not self.ssbo and not self.mixed, "GLES trim does not support compute readbacks")
        self._record(start, self.kind)

    def draw(self, op):
        super().draw(op)
        self.kind = _DRAW

    def _write(self, candidate, first, last, draws, compact):
        start = self.boundaries[first - 1] + 1 if first else self.bound
        finish = self.boundaries[last]
        calls = bytearray()
        external = []
        data_size = 0
        prefix_draws = prefix_dispatches = included = total_draws = dispatches = 0
        checkpoint = self.checkpoints.get(first) if compact else None
        empty_results = _empty_occlusion_results(self.packets, start, finish) if compact else set()
        work = []
        count = roi_start = roi_stop = 0
        for uid, (stream, a, b, kind) in enumerate(self.packets):
            if uid == start:
                if checkpoint:
                    calls.extend(checkpoint[0])
                    count += checkpoint[1]
                roi_start = count
            if uid > finish and kind != _CLOSE:
                continue
            if uid < start:
                if kind == _DRAW:
                    prefix_draws += 1
                elif kind == _DISPATCH:
                    prefix_dispatches += 1
                if kind in (_SWAP, _READBACK) or (compact and kind in (_DRAW, _DISPATCH)):
                    continue
            elif kind == _DRAW:
                index = total_draws
                total_draws += 1
                if draws is not None and not draws[0] <= index <= draws[1]:
                    continue
                included += 1
            elif kind == _DISPATCH:
                dispatches += 1
            if first == last and start <= uid <= finish and kind in (_DRAW, _DISPATCH):
                # count is the output UID after checkpoint insertion, omitted
                # prefix packets and any draw selection, before this emission.
                op = struct.unpack_from("<I", stream, a)[0] & 0xFFFFFF
                work.append((count, _WORK_APIS[op]))
            if uid in empty_results:
                # With no draws the occlusion result must be GL_FALSE. Keep
                # the call and its UID so the player still checks the driver.
                calls.extend(stream[a:b - 4])
                calls.extend(bytes(4))
            elif kind == _READBACK and _READ.unpack_from(stream, a)[-1]:
                # Host-only readback bytes cannot be consumed by later GL calls.
                calls.extend(stream[a:a + _READ.size])
                calls.extend(bytes(8))
            else:
                calls.extend(memoryview(stream)[a:b])
                if uid in self.attachments:
                    # Carbon pads before the next UID. The attachment already
                    # contains its 32-bit byte length, followed by the payload.
                    pad = bytes(-data_size % 4)
                    blob = self.attachments[uid]
                    external.extend((pad, struct.pack('<I', count), blob))
                    data_size += len(pad) + 4 + len(blob)
            count += 1
            if uid == finish:
                roi_stop = count
        if draws is not None:
            require(total_draws > draws[1], "draw range exceeds selected frame")
        require(len(calls) <= 0xffffffff, "GLES calls block too large")
        parts = [("0.calls.pvrcbn.part", len(self.header) + 4 + len(calls),
                  [self.header, struct.pack('<I', len(calls)), calls])]
        if external:
            parts.append(("0.data.pvrcbn.part", 28 + data_size,
                          [_DATA_HEADER, self.thread_id, *external]))
        capture_zip.write(candidate, parts, "zstd" if external else "deflate")
        basis = ("after previous source eglSwapBuffers" if first else
                 "after first bound eglMakeCurrent" if self.bound else "from stream start")
        regions = {
            "basis": f"{basis} through selected eglSwapBuffers",
            "init": _region(0, roi_start),
            **trim_regions.roi_ranges(_region(roi_start, roi_stop), work),
            "teardown": _region(roi_stop, count),
            "source_roi": _region(start, finish + 1),
        }
        if checkpoint:
            regions["checkpoint_bytes"] = checkpoint[2]
            regions["checkpoint_buffers"] = (checkpoint[1] - 1) // 2
        if empty_results:
            regions["empty_occlusion_results"] = len(empty_results)
        return regions, (0 if compact else prefix_draws), included, total_draws, (
            0 if compact else prefix_dispatches), dispatches

    def select(self, dest, first, last, draws=None):
        """Write a verified range. Reuse this replay for any further ranges."""
        _validate(dest, first, last, draws)
        require(last < len(self.swaps), "GLES frame range exceeds available eglSwapBuffers calls")
        expected = self.swaps[first:last + 1]
        # When a frame is independent, omit earlier drawing and compute work.
        # Never apply that optimization to partial draw selections. If a prior
        # frame contributed to the result, replay the full non-presenting prefix.
        compact = (first > 0 and draws is None and first == last
                   and (bool(self.attachments) or first in self.checkpoints))
        with TemporaryDirectory(dir=dest.parent) as folder:
            for attempt in ([True, False] if compact else [False]):
                candidate = Path(folder, f"trim-{int(attempt)}.pvrcbn")
                regions, prefix, included, total, prior_compute, compute = self._write(
                    candidate, first, last, draws, attempt)
                check = Player(candidate)
                try:
                    check.run()
                    require(len(check.swaps) == len(expected), "wrong trimmed GLES swap count")
                    if included == total:
                        require(check.swaps == expected, "trimmed GLES replay differs from source frames")
                except ValueError:
                    if attempt:
                        continue
                    raise
                os.link(candidate, dest)
                break
        result = {
            "backend": "EGL pbuffer",
            "profile": "gles",
            "first": first,
            "last": last,
            "frames": len(expected),
            "source_frames": len(self.swaps),
            "prefix_frames": first,
            "prefix_draws": prefix,
            "prefix_dispatches": prior_compute,
            "draws": included,
            "dispatches": compute,
            "source_draws_in_range": total,
            "source_frame_sha256": [sha256(frame).hexdigest() for frame in expected],
            "frame_sha256": [sha256(frame).hexdigest() for frame in check.swaps],
            "exact_source_frames": check.swaps == expected,
        }
        if first == last and len(self.swaps) > 1:
            result["regions"] = regions
        return result


def _interval(first, last):
    require(type(first) is int and type(last) is int and 0 <= first <= last,
            "expected a nonnegative inclusive range")


def _validate(dest, first, last, draws):
    _interval(first, last)
    if draws is not None:
        require(first == last, "a GLES draw range requires one frame")
        require(isinstance(draws, tuple) and len(draws) == 2, "invalid draw range")
        _interval(*draws)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)


def trim(source: Path, dest: Path, first: int, last: int, draws: tuple[int, int] | None = None) -> dict:
    """Select zero-based EGL swaps and optionally a draw interval within one frame."""
    dest = Path(dest)
    _validate(dest, first, last, draws)
    checkpoints = (first,) if first == last and first and draws is None else ()
    index = FrameIndex(Path(source), checkpoints)
    index.run()
    return index.select(dest, first, last, draws)
