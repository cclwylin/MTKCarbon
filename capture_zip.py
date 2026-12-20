"""Write Carbon calls and data parts without buffering an entire capture."""

import struct
import zipfile
import zlib

_FRAME = 4 << 20


def _seekable(output, chunks):
    try:
        import zstandard as zstd
    except ImportError as exc:
        raise ValueError("install zstandard or use --compression deflate") from exc

    compressor = zstd.ZstdCompressor(level=3)
    table = bytearray()
    crc = size = 0
    frame = bytearray()

    def emit():
        # Streaming mode leaves the input size unknown, as in PVRCarbon 2026 R2.
        encoder = compressor.compressobj()
        packed = encoder.compress(frame) + encoder.flush()
        output.write(packed)
        table.extend(struct.pack("<II", len(packed), len(frame)))
        frame.clear()

    for chunk in chunks:
        data = memoryview(chunk)
        crc = zlib.crc32(data, crc)
        size += len(data)
        while data:
            n = min(_FRAME - len(frame), len(data))
            frame.extend(data[:n])
            data = data[n:]
            if len(frame) == _FRAME:
                emit()
    if frame:
        emit()
    emit()  # empty terminal frame
    table.extend(struct.pack("<IBI", len(table) // 8, 0, 0x8F92EAB1))
    output.write(struct.pack("<II", 0x184D2A5E, len(table)))
    output.write(table)
    return crc, size


def write(path, parts, compression="zstd", *, deflate_level=1):
    """Write (member name, byte count, chunks) pairs to a new, seekable ZIP file."""
    if compression not in ("zstd", "deflate"):
        raise ValueError("unsupported capture compression")
    method = zipfile.ZIP_DEFLATED if compression == "deflate" else zipfile.ZIP_STORED
    with open(path, "xb") as dest, zipfile.ZipFile(
        dest, "w", method, compresslevel=deflate_level
    ) as archive:
        for name, length, chunks in parts:
            if compression == "deflate":
                with archive.open(name, "w", force_zip64=length >= 2000 << 20) as out:
                    for chunk in chunks:
                        out.write(chunk)
                if archive.getinfo(name).file_size != length:
                    raise ValueError("capture part length mismatch")
                continue

            # zipfile lacks seekable Zstandard. Stream the compressed bytes as
            # stored data, then update the local header and the same ZipInfo
            # zipfile uses to build its central directory. ZIP64 keeps the
            # header length fixed even when a part grows past 2 GiB.
            info = zipfile.ZipInfo(name)
            with archive.open(info, "w", force_zip64=True) as out:
                crc, size = _seekable(out, chunks)
            if size != length:
                raise ValueError("capture part length mismatch")
            info.compress_type = 93
            info.CRC = crc
            info.file_size = size
            end = dest.tell()
            dest.seek(info.header_offset)
            dest.write(info.FileHeader(zip64=True))
            dest.seek(end)
