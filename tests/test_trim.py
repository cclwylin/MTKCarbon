"""CLI validation and no-clobber publication without a Vulkan driver."""

import argparse
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import trim


class Trim(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.input = self.folder / "sample.rdc"
        self.input.write_bytes(b"RDOC")
        self.output = self.folder / "out.pvrcbn"
        self.parser = argparse.ArgumentParser()
        trim.register(self.parser.add_subparsers(required=True))

    def run_cli(self, mode="trim", *options):
        args = self.parser.parse_args([mode, str(self.input), *options, "-o", str(self.output)])
        log = StringIO()
        with redirect_stdout(log):
            args.func(args)
        return json.loads(log.getvalue())

    def test_interval(self):
        for arg, expected in [("0", (0, 0)), ("2-5", (2, 5)), ("7:7", (7, 7))]:
            self.assertEqual(trim.interval(arg), expected)
        for invalid in ("", "-1", "3-1", "2+", "1.2", "5-", "0-3-1", "1000000000"):
            with self.assertRaises(argparse.ArgumentTypeError):
                trim.interval(invalid)

    def test_reject_invalid_ranges_before_import(self):
        with patch("rdc_live.convert") as worker:
            for flags in (("--frame", "1"), ("--frames", "0-1", "--draws", "0-2"), ("--frame", "1000")):
                with self.assertRaises(ValueError):
                    self.run_cli("trim", *flags)
            worker.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_requires_pvrcbn_and_new_path(self):
        with self.assertRaisesRegex(ValueError, "positive timeout"):
            self.run_cli("convert", "--timeout", "0")
        self.output.write_bytes(b"preserve")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.run_cli("convert")
        self.assertEqual(self.output.read_bytes(), b"preserve")
        self.output = self.output.with_suffix(".gfxr")
        with self.assertRaisesRegex(ValueError, "extension"):
            self.run_cli("convert")
        self.assertFalse(self.output.exists())

    def test_failed_validation_discards_intermediate(self):
        def fail(source, dest, python, timeout):
            dest.write_bytes(b"partial")
            raise ValueError("mismatch")

        with patch("rdc_live.convert", side_effect=fail), self.assertRaisesRegex(ValueError, "mismatch"):
            self.run_cli("convert")
        self.assertEqual(list(self.folder.iterdir()), [self.input])

    def test_rdc_uses_magic_and_local_frame_zero(self):
        self.input = self.input.rename(self.input.with_suffix(".capture"))

        def convert(source, dest, python, timeout):
            self.assertEqual(source, self.input)
            self.assertEqual(python, "rdpython")
            dest.write_bytes(b"ok")
            return {"backend": "test"}

        with patch("rdc_live.convert", side_effect=convert):
            info = self.run_cli("convert", "--rdc-python", "rdpython")
        self.assertEqual(info["frame_range"], [0, 0])
        self.assertEqual(info["frames"], 1)
        self.assertEqual(self.output.read_bytes(), b"ok")

    def test_match_alpha_and_frame_offset(self):
        self.input.write_bytes(b"\0" * 4 + b"rgba")
        self.output.write_bytes(b"rgba")
        self.assertEqual(trim.compare(self.input, 1, self.output, 1), [sha256(b"rgba").hexdigest()])
        self.output.write_bytes(b"rgbb")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            trim.compare(self.input, 1, self.output, 1)

    def test_unknown_input_never_converted(self):
        self.input.write_bytes(b"capture")
        with self.assertRaisesRegex(ValueError, "convert requires"):
            self.run_cli("convert")
        with self.assertRaises(ValueError):
            self.run_cli("trim", "--frame", "0")
        self.assertFalse(self.output.exists())
