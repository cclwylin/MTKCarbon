"""Read raw PVRT.SLE data or the numbered calls members of a Carbon ZIP."""
from collections.abc import Iterator
from copy import copy
import io
from pathlib import Path
import re
import stat
import struct
import zipfile
import zlib

MAX_BYTES = 256 * 1024 * 1024
_CALLS = re.compile(r"([0-9]+)\.calls\.pvrcbn\.part")
_ZSTD = 93


def _zstd_frames(packed, expected):
    """Split the seekable Zstandard format used by 2026 R2, or a single frame."""
    if not packed.endswith(b'\xb1\xea\x92\x8f'):
        yield packed, expected
        return

    # Seekable footer: count, descriptor, magic. The table is a skippable frame.
    if len(packed) < 17:
        raise ValueError('truncated Zstandard seek table')
    count, flags = struct.unpack_from('<IB', packed, len(packed) - 9)
    stride = 12 if flags & 0x80 else 8
    table = len(packed) - 9 - count * stride
    if table < 8 or flags & 0x7c or count > 65536:
        raise ValueError('invalid Zstandard seek table')
    magic, size = struct.unpack_from('<II', packed, table - 8)
    if magic != 0x184D2A5E or size != len(packed) - table:
        raise ValueError('invalid Zstandard seek table header')
    pos = 0
    for i in range(count):
        compressed, plain = struct.unpack_from('<II', packed, table + i * stride)
        if not compressed or pos + compressed > table - 8 or plain > expected:
            raise ValueError('invalid Zstandard frame sizes')
        yield memoryview(packed)[pos:pos + compressed], plain
        pos += compressed
        expected -= plain
    if pos != table - 8 or expected:
        raise ValueError('Zstandard seek table size mismatch')


def _decode_zstd(packed, expected):
    try:
        import zstandard as zstd
    except ImportError as exc:
        raise ValueError('ZIP method 93 requires the zstandard package') from exc
    try:
        decoder = zstd.ZstdDecompressor(max_window_size=MAX_BYTES)
        out = io.BytesIO()
        for frame, size in _zstd_frames(packed, expected):
            # A frame with its own declared length overrides max_output_size.
            if zstd.frame_content_size(frame) not in (-1, size):
                raise ValueError('Zstandard content size mismatch')
            data = decoder.decompress(frame, max_output_size=max(1, size),
                                      allow_extra_data=False)
            if len(data) != size:
                raise ValueError('Zstandard decoded size mismatch')
            out.write(data)
        return out.getvalue()
    except zstd.ZstdError as exc:
        raise ValueError(f'invalid Zstandard data: {exc}') from exc


def _payload_offset(source, entry, boundary):
    # Method 93 is unavailable through zipfile before Python 3.14. Carbon
    # writes ZIP64 local extras even when the central record uses 32-bit sizes.
    source.seek(entry.header_offset)
    magic, flags, method, crc, packed, plain, name_len, extra_len = struct.unpack(
        '<4s2xHH4xIIIHH', source.read(30))
    if (magic != b'PK\x03\x04' or flags != entry.flag_bits or
            method != entry.compress_type or source.read(name_len) != entry.filename.encode()):
        raise ValueError('ZIP local header mismatch')
    extra = source.read(extra_len)
    if not flags & 8:  # Otherwise sizes and CRC follow the data.
        if packed == plain == 0xffffffff:
            kind, size, plain, packed = struct.unpack_from('<HHQQ', extra)
            if kind != 1 or size != 16:
                raise ValueError('invalid ZIP64 local sizes')
        if (crc, packed, plain) != (entry.CRC, entry.compress_size, entry.file_size):
            raise ValueError('ZIP local sizes or CRC mismatch')
    start = source.tell()
    if start + entry.compress_size > boundary:
        raise ValueError('overlapping or truncated ZIP member')
    return start


def _member(source, archive, entry, boundary):
    _payload_offset(source, entry, boundary)
    method = entry.compress_type
    if method == _ZSTD:
        payload = source.read(entry.compress_size)
        if len(payload) != entry.compress_size:
            raise ValueError('truncated Zstandard member')
        data = _decode_zstd(payload, entry.file_size)
        if zlib.crc32(data) != entry.CRC:
            raise ValueError('Zstandard member CRC mismatch')
    elif method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        if method == zipfile.ZIP_STORED and entry.compress_size != entry.file_size:
            raise ValueError('invalid stored member length')
        # ZipExtFile otherwise silently clips to the declared size. Allow one
        # extra byte so underreported output sizes are caught as well.
        checked = copy(entry)
        checked.file_size += 1
        with archive.open(checked) as stream:
            data = stream.read(checked.file_size)
    else:
        raise ValueError(f'unsupported ZIP compression method {method}')
    if len(data) != entry.file_size:
        raise ValueError('ZIP decoded size mismatch')
    return data


def _parts(archive, *, max_calls=None):
    if max_calls is None:
        max_calls = MAX_BYTES
    members = sorted(archive.infolist(), key=lambda item: item.header_offset)
    if sum(m.file_size for m in members if _CALLS.fullmatch(m.filename)) > max_calls:
        raise ValueError(f'uncompressed call data exceeds {max_calls} bytes')
    parts = {}
    seen = set()
    for i, entry in enumerate(members):
        name = entry.orig_filename
        if (not name or name != entry.filename or name in ('.', '..') or
                any(c in name for c in '/\\:\0') or entry.flag_bits & 0x61 or
                stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)):
            raise ValueError(f'unsafe ZIP entry {name!r}')
        if name in seen:
            raise ValueError(f'duplicate ZIP entry {name!r}')
        seen.add(name)
        match = _CALLS.fullmatch(name)
        if match:
            number = int(match[1])
            if number in parts:
                raise ValueError(f'duplicate calls part {number}')
            end = members[i + 1].header_offset if i + 1 < len(members) else archive.start_dir
            parts[number] = entry, end
    if not parts:
        raise ValueError('no numbered calls parts found in ZIP')
    for number in sorted(parts):
        yield parts[number]


def _check_directory(source, max_archive=MAX_BYTES + 16 * 1024 * 1024):
    # Cap metadata before zipfile materializes an object for every entry.
    length = source.seek(0, io.SEEK_END)
    if length > max_archive:
        raise ValueError('compressed bundle too large')
    source.seek(max(0, length - 65535 - 22))
    tail = source.read(65535 + 22)
    pos = tail.rfind(b'PK\x05\x06')
    if pos < 0 or pos + 22 > len(tail):
        raise ValueError('missing ZIP directory')
    size, offset, comment = struct.unpack_from('<IIH', tail, pos + 12)
    directory_end = length - 22 - comment
    if directory_end >= 76:
        source.seek(directory_end - 76)
        end64 = source.read(76)
        if end64[56:60] == b'PK\x06\x07':
            # Standard ZIP64 end record (56 bytes) and locator (20 bytes).
            if (end64[:4] != b'PK\x06\x06' or struct.unpack_from('<Q', end64, 4)[0] != 44
                    or struct.unpack_from('<Q', end64, 64)[0] != directory_end - 76):
                raise ValueError('invalid ZIP64 directory')
            size, offset = struct.unpack_from('<QQ', end64, 40)
            directory_end -= 76
    if (size > 4 * 1024 * 1024 or pos + 22 + comment != len(tail)
            or offset + size != directory_end):
        raise ValueError('invalid or oversized ZIP directory')


def read_parts(path: str | Path, *, max_calls=None) -> Iterator[tuple[str, bytes]]:
    """Yield (name, bytes) in numeric part order without extracting anything."""
    path = Path(path)
    limit = MAX_BYTES if max_calls is None else max_calls
    try:
        with path.open('rb') as source:
            prefix = source.read(8)
            source.seek(0)
            if prefix == b'PVRT.SLE':
                data = source.read(limit + 1)
                if len(data) > limit:
                    raise ValueError(f'raw part exceeds {limit} bytes')
                yield path.name, data
                return
            if not prefix.startswith(b'PK\x03\x04'):
                raise ValueError('expected a Carbon ZIP or raw PVRT.SLE part')
            _check_directory(source,limit + 16 * 1024 * 1024)
            with zipfile.ZipFile(source) as archive:
                for entry, end in _parts(archive,max_calls=limit):
                    yield entry.filename, _member(source, archive, entry, end)
    except (zipfile.BadZipFile, EOFError, NotImplementedError, OSError,
            struct.error, OverflowError, zlib.error) as exc:
        raise ValueError(f'cannot read {path}: {exc}') from exc
