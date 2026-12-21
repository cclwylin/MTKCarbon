"""Negative GLsync probes validate the recorded and live errors independently."""
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

from gles_play import Player, Stream
from gles_record import PTR, encode, sync_probe_packet


IGNORED = (1 << 64) - 1
FAILED = 0x911D


class FragmentSyncTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver.glGetError.return_value = 0x501
        self.driver.glClientWaitSync.return_value = FAILED
        self.player = Player.__new__(Player)
        self.player.ctx = SimpleNamespace(syncs={}, check=Mock(), fn=lambda name, *_: getattr(self.driver, name))

    def replay(self, packet):
        s = self.player.s = Stream.__new__(Stream)
        s.data, s.pos = packet, 0
        op = s.get() & 0xFFFFFF
        self.player.sync(op)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, struct.unpack_from("<I", packet, -4)[0]))
        self.assertEqual(s.pos, len(packet))

    def test_fence_probes_require_a_null_result(self):
        self.driver.glFenceSync.return_value = None
        for condition, flags, error in ((0xFFFFFFFF, 0, 0x500), (0x9117, 16, 0x501)):
            packet = sync_probe_packet(0xAA, condition, flags, 0, 0, error)
            self.driver.glGetError.return_value = error
            self.replay(packet)
            self.driver.glFenceSync.assert_called_with(condition, flags)
        self.assertFalse(self.player.ctx.syncs)
        self.driver.glFenceSync.return_value = 32
        with self.assertRaisesRegex(ValueError, "returned success"):
            self.replay(packet)

    def test_wait_rejections_use_none_or_recreated_fence(self):
        self.player.ctx.syncs[PTR] = 73
        for key, flags, timeout in ((0, 0, IGNORED), (PTR, 16, IGNORED), (PTR, 0, 0)):
            self.replay(sync_probe_packet(0xF5, key, flags, timeout, 0, 0x501))
            self.driver.glWaitSync.assert_called_with(73 if key else None, flags, timeout)
        for key, flags in ((0, 0), (PTR, 4)):
            packet = sync_probe_packet(0x9A, key, flags, 10000, FAILED, 0x501)
            self.replay(packet)
            self.driver.glClientWaitSync.assert_called_with(73 if key else None, flags, 10000)
        self.driver.glClientWaitSync.return_value = 0x911A
        with self.assertRaisesRegex(ValueError, "rejection mismatch"):
            self.replay(packet)
        self.assertEqual(self.player.ctx.syncs, {PTR: 73})

    def test_delete_sentinel_uses_a_retired_local_fence(self):
        self.driver.glFenceSync.return_value = 77
        self.driver.glIsSync.return_value = False
        self.replay(sync_probe_packet(0xA1, 1, 0, 0, 0, 0x501))
        self.driver.glIsSync.assert_called_once_with(77)
        self.replay(sync_probe_packet(0xA1, 0, 0, 0, 0, 0))
        self.assertEqual(self.driver.glDeleteSync.call_args_list, [call(77), call(77), call(None)])

    def test_reject_unknown_handle_blocking_wait_and_inconsistent_results_before_dispatch(self):
        self.player.ctx.syncs[PTR] = 73
        packet = sync_probe_packet(0x9A, PTR, 4, 10000, FAILED, 0x501)
        for offset, fmt, value in ((4, "Q", 0xDEADBEEF), (12, "I", 0), (16, "Q", IGNORED),
                                   (24, "Q", 2), (32, "I", 0x500), (36, "I", 0x911A),
                                   (40, "I", 0x0200003B), (52, "I", 0x502)):
            bad = bytearray(packet)
            struct.pack_into("<" + fmt, bad, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                self.replay(bytes(bad))
        self.assertFalse(self.driver.mock_calls)
        self.driver.glGetError.return_value = 0
        with self.assertRaisesRegex(ValueError, "rejection mismatch"):
            self.replay(packet)

    def test_recorder_pairs_only_immediate_error_and_does_not_create_a_frame(self):
        raw = struct.pack("<IIQIQIII", 0x116, 0x9A, PTR, 4, 10000, FAILED, 0x10A, 0x501)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(raw, 1, fragment_probe=True)
        with self.assertRaises(ValueError):
            encode(raw, 1)
        for bad in (raw[:-1], raw[:-8] + bytes(8), raw[:-4] + bytes(4)):
            with self.assertRaises(ValueError):
                encode(bad, 1, fragment_probe=True)
        for args in ((0xAA, 0x9117, 0, 0, 0, 0x501), (0x9A, PTR, 4, 10000, 0, 0x501),
                     (0xF5, PTR, 0, IGNORED, 0, 0x501), (0xA1, 2, 0, 0, 0, 0x501)):
            with self.assertRaises(ValueError):
                sync_probe_packet(*args)
