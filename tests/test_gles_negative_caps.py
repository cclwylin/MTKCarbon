"""GLES31 debug state.enable and state.disable capability errors."""

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

from gles_play import Player, Stream


CAPS = ((42, "glEnable"), (38, "glDisable"))
INVALID_CAP = 0xFFFFFFFF
RESTART = 0x8D69
INVALID_ENUM = 0x500
GET_ERROR = struct.pack("<IQI", 0x0200003C, 0, INVALID_ENUM)


class NegativeCapabilityTests(unittest.TestCase):
    def prepare(self, op, cap=INVALID_CAP, errors=(INVALID_ENUM,), query=GET_ERROR, live=INVALID_ENUM):
        player = Player.__new__(Player)
        player.current = 1
        player.s = Stream.__new__(Stream)
        player.s.pos = 0
        player.s.data = struct.pack(f"<IQ{len(errors)}I", cap, len(errors), *errors) + query
        self.driver = Mock()
        self.driver.glGetError.return_value = live
        player.ctx = SimpleNamespace(context=1, restart=op == 38, check=Mock(),
                                     fn=lambda name, *_: getattr(self.driver, name))
        return player

    def test_rejected_capability_checks_driver_and_leaves_application_query(self):
        for op, name in CAPS:
            with self.subTest(name=name):
                player = self.prepare(op)
                player.gl(op)
                self.assertEqual(self.driver.mock_calls, [getattr(call, name)(INVALID_CAP), call.glGetError()])
                self.assertEqual(player.s.data[player.s.pos:], GET_ERROR)
                self.assertEqual(player.ctx.restart, op == 38)

    def test_reject_inconsistent_error_before_dispatch_or_state_change(self):
        for op, name in CAPS:
            for change in (dict(cap=RESTART), dict(errors=(INVALID_ENUM, INVALID_ENUM)),
                           dict(errors=(0x501,), query=struct.pack("<IQI", 0x0200003C, 0, 0x501)),
                           dict(query=b""), dict(query=GET_ERROR[:-1]),
                           dict(query=struct.pack("<IQI", 0x0200003C, 0, 0))):
                with self.subTest(name=name, change=change):
                    player = self.prepare(op, **change)
                    with self.assertRaises(ValueError):
                        player.gl(op)
                    self.assertFalse(self.driver.mock_calls)
                    self.assertEqual(player.ctx.restart, op == 38)

    def test_missing_or_different_live_error_is_a_mismatch(self):
        for op, name in CAPS:
            for live in (0, 0x502):
                with self.subTest(name=name, live=live):
                    player = self.prepare(op, live=live)
                    with self.assertRaisesRegex(ValueError, "error mismatch"):
                        player.gl(op)
                    self.driver.glGetError.assert_called_once_with()

    def test_successful_restart_toggle_needs_no_query(self):
        for op, name in CAPS:
            with self.subTest(name=name):
                player = self.prepare(op, cap=RESTART, errors=(), query=b"")
                player.gl(op)
                self.assertEqual(self.driver.mock_calls, [getattr(call, name)(RESTART)])
                self.assertEqual(player.ctx.restart, op == 42)
