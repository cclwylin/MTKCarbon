"""Require the three CTS buffers before accepting a descriptor-combination limitation."""

from hashlib import sha256
import struct
import unittest

from repair_status import current_verdict, descriptor_layout_readback
from vk_all_cross import isolated


CASE = ("dEQP-VK.binding_model.descriptor_combination.basic."
        "descriptor_buffer_and_legacy_descriptor_in_command_buffer")
# vktBindingDescriptorCombinationTests.cpp, expectedResults in invalidate order.
RANGES = (
    struct.pack("<Q16I", 64, 1, 6, 11, 16, 21, 26, 31, 36, 41, 46, 51, 56, 61, 66, 71, 76),
    struct.pack("<Q16I", 64, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 36, 39, 42, 45, 48, 51),
    struct.pack("<Q16I", 64, 3, 9, 15, 21, 27, 33, 39, 45, 51, 57, 63, 69, 75, 81, 87, 93),
)


def evidence(raw=b"".join(RANGES)):
    digest = sha256(raw).hexdigest()
    error = " exit 1 PVRCarbon|ERROR: Failed to play vkGetDescriptorSetLayoutSizeEXT (Frame 0 Call {}): 'Unimplemented'"
    return dict(
        case=CASE, status="cross_error", native="Pass", readbacks=3, native_sha256=digest,
        pvr_to_mtk=dict(match=True, capture_sha256=digest, replay_sha256=digest),
        mtk_to_pvr=dict(match=False, error="pvrplay" + error.format(58), capture_sha256=digest),
        vendor_self=dict(match=False, batch_size=1, error="pvrself" + error.format(61)),
        mtk_self=dict(match=True, batch_size=1, replay_sha256=digest),
    )


class DescriptorCombination(unittest.TestCase):
    def test_exact_singleton(self):
        self.assertTrue(isolated(CASE))
        self.assertEqual(descriptor_layout_readback(CASE), b"".join(RANGES))
        self.assertEqual(current_verdict(evidence()), "vendor_layout_play_unimplemented")
        sibling = CASE.rsplit(".", 1)[0] + ".descriptor_buffer_capture_replay_with_custom_border_color"
        for other in (sibling, CASE + "_extra"):
            self.assertFalse(isolated(other))
            self.assertEqual(current_verdict(dict(evidence(), case=other)), "unresolved")

    def test_order_lengths_and_each_result_matter_even_if_hashes_agree(self):
        first, second, third = RANGES
        for raw in (first, first + third + second, first + second + third + first):
            self.assertEqual(current_verdict(evidence(raw)), "unresolved")
        for start in (0, 72, 144):
            for offset in (start, start + 71):
                raw = bytearray(b"".join(RANGES))
                raw[offset] ^= 1
                self.assertEqual(current_verdict(evidence(raw)), "unresolved")

    def test_require_three_ranges_and_both_singleton_controls(self):
        row = evidence()
        for count in (1, 2, 3.0, 4):
            self.assertEqual(current_verdict(dict(row, readbacks=count)), "unresolved")
        for key in ("vendor_self", "mtk_self"):
            for control in ({}, dict(row[key], batch_size=2)):
                self.assertEqual(current_verdict(dict(row, **{key: control})), "unresolved")
        for key in ("vendor_self", "mtk_to_pvr"):
            altered = dict(row[key], error="Unimplemented")
            self.assertEqual(current_verdict(dict(row, **{key: altered})), "unresolved")
