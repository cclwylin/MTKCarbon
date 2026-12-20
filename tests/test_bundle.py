"""Small in-memory fixtures model Carbon ZIP members, including method 93."""
import io
from pathlib import Path
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

import bundle

try:
    import zstandard as zstd
except ImportError:
    zstd = None


NAME = '0.calls.pvrcbn.part'
DATA = b'PVRT.SLE' + bytes(range(32))


def make_zip(parts, method=zipfile.ZIP_STORED):
    contents = io.BytesIO()
    with zipfile.ZipFile(contents, 'w', compression=method) as archive:
        for name, data in parts:
            archive.writestr(name, data)
    return bytearray(contents.getvalue())


def zstd_zip(packed, size=len(DATA), crc=None):
    # Start with a stored ZIP so these fixtures work before Python 3.14.
    blob = make_zip([(NAME, packed)])
    central = blob.rindex(b'PK\x01\x02')
    for method, checksum in [(8, 14), (central + 10, central + 16)]:
        struct.pack_into('<H', blob, method, 93)
        struct.pack_into('<III', blob, checksum, zlib.crc32(DATA) if crc is None else crc,
                         len(packed), size)
    return blob


def seekable():
    # The official encoder ends with an empty frame and a skippable seek table.
    compressor = zstd.ZstdCompressor(write_content_size=False)
    parts = (DATA[:10], DATA[10:], b'')
    frames = [compressor.compress(p) for p in parts]
    table = b''.join(struct.pack('<II', len(f), len(p)) for f, p in zip(frames, parts))
    table += struct.pack('<IBI', len(frames), 0, 0x8f92eab1)
    return b''.join(frames) + struct.pack('<II', 0x184d2a5e, len(table)) + table


class BundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'test.pvrcbn'

    def read(self, blob):
        self.path.write_bytes(blob)
        return list(bundle.read_parts(self.path))

    def test_raw(self):
        self.assertEqual(self.read(DATA), [(self.path.name, DATA)])

    def test_numeric_order_and_ignored_metadata(self):
        parts = [('10.calls.pvrcbn.part', b'ten'), ('0.meta', b'ignore'),
                 ('2.calls.pvrcbn.part', b'two'), (NAME, DATA)]
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            with self.subTest(method=method):
                self.assertEqual(self.read(make_zip(parts, method)),
                                 [parts[3], parts[2], parts[0]])
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_size_limit(self):
        with patch.object(bundle, 'MAX_BYTES', len(DATA) - 1):
            for blob in (DATA, make_zip([(NAME, DATA[:10]), ('1.calls.pvrcbn.part', DATA[10:])])):
                with self.assertRaises(ValueError):
                    self.read(blob)

    def test_invalid_files(self):
        archive = make_zip([(NAME, DATA)])
        for blob in (b'', b'not a recording', archive[:-7], make_zip([('a', DATA)])):
            with self.assertRaises(ValueError):
                self.read(blob)

    def test_unsafe_entries_and_duplicate_numbers(self):
        symlink = zipfile.ZipInfo('link')
        symlink.external_attr = stat.S_IFLNK << 16
        for bad in ('../escape', 'C:\\name', '/absolute', '00.calls.pvrcbn.part', symlink):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                self.read(make_zip([(NAME, DATA), (bad, DATA)]))

    def test_corrupt_zip_fields(self):
        for field in (0, 8, 14, 18, 22, 30, 30 + len(NAME)):
            archive = make_zip([(NAME, DATA)])
            archive[field] ^= 1
            with self.assertRaises(ValueError):
                self.read(archive)
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            for field in (16, 20, 24):
                archive = make_zip([(NAME, DATA)], method)
                archive[archive.rindex(b'PK\x01\x02') + field] ^= 1
                with self.subTest(method=method, field=field), self.assertRaises(ValueError):
                    self.read(archive)

    def test_misleading_uncompressed_length(self):
        # The headers and CRC both describe a shorter prefix of the real data.
        archive = make_zip([(NAME, DATA)], zipfile.ZIP_DEFLATED)
        central = archive.rindex(b'PK\x01\x02')
        for offset in (14, central + 16):
            struct.pack_into('<I', archive, offset, zlib.crc32(DATA[:-1]))
            struct.pack_into('<I', archive, offset + 8, len(DATA) - 1)
        with self.assertRaises(ValueError):
            self.read(archive)

    @unittest.skipUnless(zstd, 'optional zstandard package unavailable')
    def test_zstd(self):
        for packed in (zstd.ZstdCompressor().compress(DATA), seekable()):
            self.assertEqual(self.read(zstd_zip(packed)), [(NAME, DATA)])

    @unittest.skipUnless(zstd, 'optional zstandard package unavailable')
    def test_zstd_bounds_and_checksums(self):
        frame = zstd.ZstdCompressor(write_content_size=False).compress(DATA)
        table = bytearray(seekable())
        table[-17] ^= 1
        for blob in (zstd_zip(frame, crc=0), zstd_zip(frame, size=10),
                     zstd_zip(frame[:-1]), zstd_zip(table), zstd_zip(seekable()[:-2]),
                     zstd_zip(zstd.ZstdCompressor().compress(DATA), size=10)):
            with self.assertRaises(ValueError):
                self.read(blob)


if __name__ == '__main__':
    unittest.main()
