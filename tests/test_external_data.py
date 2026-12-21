"""Mapped writes in a PVRCarbon 2026 R2 data part use aligned UID headers."""

import io
import struct
from unittest.mock import patch
import unittest

import full_stream


THREAD = struct.pack("<Q", 42)
HEADER = full_stream._DATA_HEADER + THREAD


def record(uid, payload):
    return struct.pack("<II", uid, len(payload)) + payload


def decode(body):
    records = {}
    full_stream._external(HEADER + body, THREAD, records)
    return b"".join(records.values())


class ExternalDataTests(unittest.TestCase):
    def test_raw_part_read_is_bounded_by_its_actual_size(self):
        class SmallFile(io.BytesIO):
            def read(self, n=-1):
                if n > 17:
                    raise MemoryError
                return super().read(n)

        data = b"PVRT.SLE" + bytes(8)
        with patch("builtins.open", return_value=SmallFile(data)), \
                patch.object(full_stream, "_calls", return_value=(THREAD, b"calls")):
            self.assertEqual(full_stream._read("sample"), ([b"calls"], {}))
        with patch("builtins.open", return_value=SmallFile(data)), \
                patch.object(full_stream, "_MAX_CALLS", 15), self.assertRaisesRegex(ValueError, "raw part limit"):
            full_stream._read("sample")

    def test_only_intervening_headers_are_aligned(self):
        body = (
            record(21, b"a") + b"\0\0\0"
            + record(24, b"bc") + b"\0\0"
            + record(27, b"def") + b"\0"
            + record(30, b"ghij")
            + record(33, b"k")
        )
        expected = b"".join(
            struct.pack("<I", len(payload)) + payload
            for payload in (b"a", b"bc", b"def", b"ghij", b"k")
        )
        self.assertEqual(decode(body), expected)

    def test_reject_invalid_padding_and_incomplete_next_record(self):
        first, second = record(21, b"a"), record(24, b"bc")
        for tail in (second, b"\0\1\0" + second, b"\0", b"\0\0\0", b"\0\0\0" + second[:-1]):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                decode(first + tail)

    def test_incomplete_external_flush_is_not_a_valid_payload(self):
        with self.assertRaisesRegex(ValueError, "truncated external write"):
            decode(struct.pack("<II", 1, 0xFFFFFFFF) + bytes(4088))

    def test_uid_order_and_payload_length_still_checked(self):
        first = record(21, b"a") + b"\0\0\0"
        for uid, payload in ((21, b"b"), (20, b"b"), (24, b"")):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                decode(first + record(uid, payload))
