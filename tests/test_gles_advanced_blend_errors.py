"""Zero-count advanced blend draws still have to fail on the live driver."""
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gles_play import Player, Stream


def packet(mode=4, kind=0x1405, token=0, payload=b"", error=0x502):
    data = struct.pack("<IIIQ", mode, 0, kind, token)
    if token:
        data += struct.pack("<Q", len(payload)) + payload
    return data + struct.pack("<QQIIQI", 0, 1, error, 0x0200003C, 0, error)


class AdvancedBlendDrawTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver.glIsEnabled.return_value = 1
        self.driver.glCheckFramebufferStatus.return_value = 0x8CD5
        self.driver.glGetError.return_value = 0x502
        self.state = {0x8009: 0x9294, 0x883D: 0x9294, 0x8B8D: 12,
                      0x8825: 0x405, 0x8826: 0, 0x8CA6: 0, 0x85B5: 0, 0x8895: 0}
        self.player = Player.__new__(Player)
        self.ctx = self.player.ctx = SimpleNamespace(
            bound_program=2, objects={2: 12}, vao=0, enabled=set(), bindings={},
            binding=self.state.__getitem__, fn=lambda name, *_: getattr(self.driver, name),
            check=Mock())

    def replay(self, data):
        s = self.player.s = Stream.__new__(Stream)
        s.data, s.pos = data, 0
        self.player.draw(41)
        self.assertEqual(s.pos, len(data) - 16)
        self.assertEqual(s.get("IQI"), (0x0200003C, 0, 0x502))

    def test_qualifier_mismatch_and_two_draw_buffers(self):
        self.replay(packet())
        self.driver.glDrawElements.assert_called_once_with(4, 0, 0x1405, None)
        self.driver.glGetError.assert_called_once_with()
        self.state.update({0x8CA6: 9, 0x8825: 0x8CE0, 0x8826: 0x8CE1})
        for equation in (*range(0x9294, 0x929D), 0x929E, 0x92A0, *range(0x92AD, 0x92B1)):
            self.state[0x8009] = self.state[0x883D] = equation
            self.replay(packet())
        self.assertEqual(self.driver.glDrawElements.call_count, 16)
        self.assertEqual(self.driver.glGetError.call_count, 16)

    def test_missing_or_bad_error_and_non_null_indices(self):
        for data in (packet(mode=1), packet(kind=0x1403), packet(token=1),
                     packet(token=1, payload=bytes(4)), packet(error=0x500),
                     packet()[:-16], packet()[:-4] + bytes(4)):
            with self.assertRaises(ValueError):
                self.replay(data)
        self.driver.glDrawElements.assert_not_called()

    def test_live_state_must_match(self):
        for overrides in ({0x85B5: 1}, {0x8895: 1}, {0x8B8D: 8}, {0x8CA6: 1},
                          {0x883D: 0x9295}, {0x8009: 0x8006, 0x883D: 0x8006},
                          {0x8009: 0x929D, 0x883D: 0x929D}):
            saved = self.state.copy()
            self.state.update(overrides)
            with self.assertRaises(ValueError):
                self.replay(packet())
            self.state.update(saved)
        self.driver.glIsEnabled.return_value = 0
        with self.assertRaises(ValueError):
            self.replay(packet())
        self.driver.glIsEnabled.return_value = 1
        self.driver.glCheckFramebufferStatus.return_value = 0x8CD7
        with self.assertRaises(ValueError):
            self.replay(packet())
        self.driver.glDrawElements.assert_not_called()

    def test_stale_or_different_driver_error_cannot_match(self):
        self.ctx.check.side_effect = ValueError("stale")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.replay(packet())
        self.driver.glDrawElements.assert_not_called()
        self.ctx.check.side_effect = None
        for error in (0, 0x500):
            self.driver.glGetError.return_value = error
            with self.assertRaisesRegex(ValueError, "glDrawElements error mismatch"):
                self.replay(packet())
        self.assertEqual(self.driver.glDrawElements.call_count, 2)
