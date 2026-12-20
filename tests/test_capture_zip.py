"""Exercise the capture writer using the same readers as independent replay."""

import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import bundle
import capture_zip
import full
import full_stream
import writer


class CaptureZipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "test.pvrcbn"

    def test_seekable_frames_ignore_input_chunk_boundaries(self):
        name = "0.calls.pvrcbn.part"
        data = b"abcd" * (1 << 20) + b"end"
        chunks = [data[:3], data[3:-1], data[-1:]]
        capture_zip.write(self.path, [(name, len(data), iter(chunks))])
        with self.path.open("rb") as f, zipfile.ZipFile(f) as z:
            entry = z.getinfo(name)
            self.assertEqual(entry.compress_type, 93)
            bundle._payload_offset(f, entry, z.start_dir)
            frames = bundle._zstd_frames(f.read(entry.compress_size), entry.file_size)
            self.assertEqual([n for _, n in frames], [4 << 20, 3, 0])
        self.assertEqual(list(bundle.read_parts(self.path)), [(name, data)])

    def test_external_data_and_old_compact_logs(self):
        raw, data = self.root / "events", self.root / "data"
        old = writer.setup()
        manifest = writer.physical_device()
        compact = struct.pack("<IQQ", 0x04020000, writer.INSTANCE, writer.PHYSICAL)
        end = writer.call(1, "QQ", writer.INSTANCE, 0)
        data.write_bytes(struct.pack("<II", 3, 3) + b"abc")
        prefix = struct.pack("<4I", 0x04020007, 126, 1 << 22, 0)
        for method, code in (("zstd", 93), ("deflate", 8)):
            for desc in (manifest, compact):
                with self.subTest(method=method, compact=desc == compact):
                    raw.write_bytes(old.replace(manifest, desc) + end)
                    with patch.object(full, "_manifest", return_value=bytearray(prefix)):
                        full.write(self.path, raw, data=data, compression=method)
                    with zipfile.ZipFile(self.path) as z:
                        self.assertEqual([m.compress_type for m in z.infolist()], [code, code])
                    threads, records = full_stream._read(self.path)
                    self.assertEqual(threads, [prefix + old + end])
                    self.assertEqual(records, {3: struct.pack("<I", 3) + b"abc"})
                    self.path.unlink()

    def test_call_blocks_and_truncated_log(self):
        chunks = full._calls(io.BytesIO(b"12345678"), 10, b"ab", 4)
        expected = b"".join(struct.pack("<I", len(b)) + b for b in (b"ab12", b"3456", b"78"))
        self.assertEqual(b"".join(chunks), expected)
        with self.assertRaisesRegex(ValueError, "truncated"):
            list(full._calls(io.BytesIO(b"1234"), 10, b"ab", 4))

    def test_deflate_without_zstandard(self):
        part = [("0.calls.pvrcbn.part", 3, [b"abc"])]
        with patch.dict("sys.modules", {"zstandard": None}):
            with self.assertRaisesRegex(ValueError, "--compression deflate"):
                capture_zip.write(self.path, part)
            backup = self.root / "backup.pvrcbn"
            capture_zip.write(backup, part, "deflate")
            self.assertEqual(list(bundle.read_parts(backup)), [("0.calls.pvrcbn.part", b"abc")])

    def test_never_overwrite_or_accept_incorrect_lengths(self):
        self.path.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            capture_zip.write(self.path, [])
        self.assertEqual(self.path.read_bytes(), b"existing")
        for method in ("zstd", "deflate"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "length"):
                capture_zip.write(self.root / method, [("part", 4, [b"abc"])], method)
