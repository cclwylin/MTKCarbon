"""Carbon 0.17 windowed snapshot decoding without a driver or a recording."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from snapshot_vk import Decoder, OPCODES, registry_path
from writer import call, pack


_XCB = b"VK_KHR_xcb_surface"
_WINDOW = pack("IIIQIQQiiIIII", 5, 1, 0x30006, 11, 0x30007, 12, 11, -3, 2, 16, 8, 0x04030007, 0)
_MANIFEST = (
    call(0x30000, "QQQ", 13, 1, 14)
    + pack("IIQ", 122, 1000059001, 0) + bytes(868)
    + pack("IIQ", 123, 1000059006, 0) + bytes(472)
    + pack("IIQ", 125, 1000059000, 0) + bytes(220)
    + pack("IQIQ", 124, 1, 1000059005, 0) + bytes(24)
    + pack("IQQ", 104, 1, 256) + bytes(260) + pack("I", 0)
)
_DEVICE = (
    call(0x1000B, "QQIQI", 14, 1, 3, 0, 0)
    + pack("IQQ", 1, 1, 1)
    + pack("IQIIIQQf", 2, 0, 0, 0, 1, 1, 1, 1.0)
    + pack("IQIQQ", 0, 0, 0, 0, 0)
    + pack("QQiQ", 0, 1, 0, 15)
)
_SURFACE = call(0x100A4, "QQIQIQIQQiQ", 13, 1, 1000005000, 0, 0, 11, 12, 0, 1, 0, 16)
_DRAW = call(0x1006A, "QIIII", 19, 7, 1, 0, 0)


def names(*values):
    return pack("IQQ", len(values), 1, len(values)) + b"".join(
        pack("QQ", 1, len(name)) + name + bytes(-len(name) % 4) for name in values
    )


def prefix(*extensions):
    # A layer bearing the same name must never be mistaken for the extension.
    return (
        _WINDOW + call(0x10000, "QIQIQ", 1, 1, 0, 0, 0) + names(_XCB)
        + names(*extensions) + pack("QQiQ", 0, 1, 0, 13) + _MANIFEST
    )


_PREFIX = prefix(b"VK_KHR_surface", _XCB)
_START = _PREFIX + _DEVICE


class SnapshotHeader(unittest.TestCase):
    def test_extension_span_excludes_token_and_ignores_layer_name(self):
        p = Decoder(_START)
        self.assertEqual((p.instance, p.physical, p.width, p.height), (13, 14, 16, 8))
        self.assertEqual(p.instance_offset, len(_WINDOW))
        self.assertEqual(p.manifest_offset, len(_PREFIX) - len(_MANIFEST))
        self.assertEqual(p.start, len(_PREFIX))
        first, end = p.xcb_extension
        self.assertEqual(_START[first:end], pack("Q", 18) + _XCB + bytes(2))
        self.assertEqual(end, p.manifest_offset - 28)
        self.assertIsNone(Decoder(prefix(b"VK_KHR_surface") + _DEVICE).xcb_extension)
        with self.assertRaisesRegex(ValueError, "duplicate XCB"):
            Decoder(prefix(_XCB, _XCB) + _DEVICE)

    def test_short_or_inconsistent_headers_are_not_resynchronized(self):
        for end in (0, len(_WINDOW) - 1, len(_PREFIX) - 4, len(_PREFIX) + 23):
            with self.subTest(end=end), self.assertRaises(ValueError):
                Decoder(_START[:end])
        for offset in (32, 48, len(_PREFIX) - len(_MANIFEST) + 4, len(_PREFIX) + 4):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                Decoder(_START[:offset] + bytes(8) + _START[offset + 8:] + _DEVICE)

    def test_missing_and_invalid_explicit_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            xml = Path(directory) / "vk.xml"
            with patch.dict(os.environ, VK_XML=str(xml)):
                for contents in (None, "<registry>", "<registry/>"):
                    if contents is not None:
                        xml.write_text(contents)
                    with self.subTest(contents=contents), self.assertRaisesRegex(ValueError, "VK_XML"):
                        next(Decoder(_START).calls())


@unittest.skipUnless(registry_path().is_file(), "Vulkan registry vk.xml unavailable")
class SnapshotPackets(unittest.TestCase):
    def test_blob_and_external_data_boundaries(self):
        blob = _DRAW + _SURFACE
        update = call(0x10075, "6Q", 19, 42, 0, len(blob), 1, len(blob)) + blob
        external = call(0x30003, "QQQ", 44, 0, (1 << 64) - 1)
        packets = [_DEVICE, _SURFACE, update, external, _DRAW]
        p = Decoder(_PREFIX + b"".join(packets))
        expected = len(_PREFIX)
        names_seen = []
        for packet, (pos, name, args, result) in zip(packets, p.calls(), strict=True):
            names_seen.append(name)
            self.assertEqual((pos, p.pos), (expected, expected + len(packet)))
            self.assertEqual(p.opcode, OPCODES[name])
            self.assertEqual(p.external, name == "MappedWrite")
            if name == "vkCreateDevice":
                self.assertEqual((args["pDevice"], result), (15, 0))
            if name == "vkCreateXcbSurfaceKHR":
                self.assertEqual(args["pSurface"], 16)
            expected = p.pos
        self.assertEqual(names_seen, [
            "vkCreateDevice", "vkCreateXcbSurfaceKHR", "vkCmdUpdateBuffer", "MappedWrite", "vkCmdDraw"
        ])

    def test_invalid_packets_and_truncated_payloads(self):
        bad_surface = _SURFACE[:4] + pack("Q", 21) + _SURFACE[12:]
        for tail in (bad_surface, _SURFACE[:-1], _DRAW[:-1], call(0x30003, "QQQ", 44, 0, 16),
                     call(0x10075, "6Q", 19, 42, 0, 4, 1, 8) + _DRAW, pack("I", 0xDEADBEEF)):
            with self.subTest(tail=tail[:8]), self.assertRaises(ValueError):
                list(Decoder(_START + tail).calls())

    def test_mistagged_buffer_barrier_requires_setup_and_synthetic_handle(self):
        def barrier(op, handle):
            return (
                call(op, "QIIIIQ", handle, 1, 1, 0, 0, 0)
                + pack("IQQ", 1, 1, 1)
                + pack("IQIIIIQQQ", 45, 0, 0, 0, 0, 0, 123, 0, 32)
                + pack("IQ", 0, 0)
            )

        synthetic = (1 << 64) - 1
        p = Decoder(_START + barrier(0x1007E, synthetic))
        _, _, args, _ = list(p.calls())[-1]
        self.assertEqual(args["pBufferMemoryBarriers"][0]["buffer"], 123)
        self.assertEqual(p.initialization_barriers, 1)
        for op, handle in ((0x7E, synthetic), (0x1007E, 17)):
            with self.assertRaisesRegex(ValueError, "VkBufferMemoryBarrier"):
                list(Decoder(_START + barrier(op, handle)).calls())
