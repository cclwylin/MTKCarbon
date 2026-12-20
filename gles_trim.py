"""Trim trusted, single-context GLES pbuffer bundles using live packet decoding.

A prefix replays the original setup and earlier GL work to reconstruct state.
Only selected frames have presentation boundaries. The source and candidate
are executed on local EGL before export.
"""

import os
import struct
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from bundle import read_parts
from gles_play import Player, require
from reader import blocks

_READ = struct.Struct("<7IQ8x")  # glReadPixels opcode, arguments, pointer, error list


class _Selection(Player):
    def __init__(self, source, first, last, draws):
        super().__init__(source)
        require(
            not self.s.pending and not self.s.external,
            "GLES trim needs one thread with inline payloads",
        )
        self.first, self.last, self.draws = first, last, draws
        self.calls = bytearray()
        self.draw_index = 0
        self.included = 0
        self.prefix_draws = 0
        self.total_draws = 0
        self.context_count = self.surface_count = 0
        self.end = 0

    def _packet(self, start, keep):
        require(start == self.end and self.s.pos > start, "noncontiguous GLES stream")
        self.end = self.s.pos
        if keep:
            self.calls.extend(memoryview(self.s.data)[start : self.end])

    def egl(self, op):
        start = self.s.pos - 4
        frame = len(self.swaps)
        super().egl(op)
        if op == 2 and self.contexts:
            self.context_count += 1
        if op == 3:
            self.surface_count += 1
        require(
            max(self.context_count, self.surface_count) <= 1,
            "multiple GLES contexts or surfaces are unsupported",
        )
        if op == 20:  # eglSwapBuffers
            if self.draws and frame == self.first:
                require(self.draw_index > self.draws[1], "draw range exceeds selected frame")
            self.draw_index = 0
            keep = self.first <= frame <= self.last
        else:
            # Keep teardown, but never run later frame commands in the output.
            keep = frame <= self.last or op in (6, 7, 21) or (op == 16 and not self.current)
        self._packet(start, keep)

    def gl(self, op):
        start = self.s.pos - 4
        frame = len(self.swaps)
        self.keep = frame <= self.last
        if op == 92:  # glReadPixels
            require(
                not self.ctx.bindings.get(0x88EB), "GLES trim does not support pixel pack buffers"
            )
        super().gl(op)
        require(not self.ssbo and not self.mixed, "GLES trim does not support compute readbacks")
        if op == 92:
            # Host outputs have no GL consumers. Retain explicit reads only
            # in the requested window, with an empty returned-data array.
            self.keep = self.first <= frame <= self.last
            if self.keep and _READ.unpack_from(self.s.data, start)[-1]:
                self._packet(start, False)
                self.calls.extend(self.s.data[start : start + _READ.size])
                self.calls.extend(bytes(8))
                return
        self._packet(start, self.keep)

    def draw(self, op):
        # This hook follows the player's dispatch for all supported draw
        # forms, including indexed, instanced and indirect commands.
        super().draw(op)
        frame = len(self.swaps)
        if frame < self.first:
            self.prefix_draws += 1
        elif frame <= self.last:
            self.total_draws += 1
            if self.draws:
                self.keep = self.draws[0] <= self.draw_index <= self.draws[1]
            self.included += self.keep
        self.draw_index += 1


def _interval(first, last):
    require(
        type(first) is int and type(last) is int and 0 <= first <= last,
        "expected a nonnegative inclusive range",
    )


def trim(
    source: Path, dest: Path, first: int, last: int, draws: tuple[int, int] | None = None
) -> dict:
    """Select zero-based EGL swaps and optionally a draw interval in a single frame."""
    _interval(first, last)
    if draws is not None:
        require(first == last, "a GLES draw range requires one frame")
        require(isinstance(draws, tuple) and len(draws) == 2, "invalid draw range")
        _interval(*draws)
    source, dest = Path(source), Path(dest)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    parts = list(read_parts(source))
    require(len(parts) == 1, "GLES trim needs one calls part")
    part = parts[0][1]
    _, spans = blocks(part)
    header = part[: spans[0][0] - 4]
    player = _Selection(source, first, last, draws)
    decoded, packed = memoryview(player.s.data), memoryview(part)
    offset = 0
    for a, b in spans:
        require(decoded[offset : offset + b - a] == packed[a:b], "calls stream changed")
        offset += b - a
    require(offset == len(decoded), "calls stream changed")
    del part, parts, decoded, packed
    player.run()
    require(last < len(player.swaps), "GLES frame range exceeds available eglSwapBuffers calls")
    expected = player.swaps[first : last + 1]
    with TemporaryDirectory(dir=dest.parent) as folder:
        candidate = Path(folder) / "trim.pvrcbn"
        with (
            ZipFile(candidate, "x", ZIP_DEFLATED) as z,
            z.open("0.calls.pvrcbn.part", "w") as out,
        ):
            out.write(header)
            out.write(struct.pack("<I", len(player.calls)))
            out.write(player.calls)
        check = Player(candidate)
        check.run()
        require(len(check.swaps) == len(expected), "wrong trimmed GLES swap count")
        if player.included == player.total_draws:
            require(check.swaps == expected, "trimmed GLES replay differs from source frames")
        # Publish only a verified archive, without replacing an existing file.
        os.link(candidate, dest)
    return {
        "backend": "EGL pbuffer",
        "profile": "gles",
        "first": first,
        "last": last,
        "frames": len(expected),
        "source_frames": len(player.swaps),
        "prefix_frames": first,
        "prefix_draws": player.prefix_draws,
        "draws": player.included,
        "source_draws_in_range": player.total_draws,
        "source_frame_sha256": [sha256(frame).hexdigest() for frame in expected],
        "frame_sha256": [sha256(frame).hexdigest() for frame in check.swaps],
        "exact_source_frames": check.swaps == expected,
    }
