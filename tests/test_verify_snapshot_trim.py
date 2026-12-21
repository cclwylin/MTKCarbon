"""Verify visible ToTxt calls across setup hoisting and legacy snapshots."""

import unittest
from unittest.mock import patch

import trim_regions
import verify_snapshot_trim as verifier


ACQUIRE = "vkAcquireNextImageKHR"
PRESENT = "vkQueuePresentKHR"
SOURCE = [(99, 1, PRESENT), (100, 2, "vkWaitForFences"), (101, 2, ACQUIRE),
          # UIDs 102–103 are setup. UID 104 is a hidden application MappedWrite.
          (105, 2, "vkCmdDraw"), (106, 2, "vkQueueSubmit"), (107, 2, PRESENT)]


def fixture(*, hoisted=True, early=False, extra=None):
    init = ["instance_manifest", "vkCreateInstance", "vkCreateDevice"]
    roi = ["vkWaitForFences"]
    setup = ["vkCreateBuffer", "vkQueueWaitIdle"]
    if early:
        init.extend([ACQUIRE, "vkQueueSubmit"])
    else:
        roi.append(ACQUIRE)
    (init if hoisted else roi).extend(setup)
    if early:
        init.append("vkQueueSubmit")
    roi.extend([extra or "mapped_write", "vkCmdDraw", "vkQueueSubmit", PRESENT])
    calls = init + roi + ["vkDeviceWaitIdle", "vkDestroyInstance"]
    log = f"MTKCarbon: replayed {len(calls) - 2} records, 1 presents"
    regions = trim_regions.vulkan_index(calls, len(init), "setup", log)
    regions["source_roi"] = dict(first_uid=100, last_uid=107)
    regions["setup"] = (dict(hoisted=True, moved_records=2, acquire_in_init=early)
                        if hoisted else dict(hoisted=False, reason="unsupported setup"))
    for label in ("init", "roi", "teardown"):
        region = regions[label]
        group = calls[region["first_uid"]:region["last_uid"] + 1]
        region["queue_wait_idle_count"] = group.count("vkQueueWaitIdle")
        region["device_wait_idle_count"] = group.count("vkDeviceWaitIdle")
    regions["frame_roi"] = regions["roi"].copy()
    rows = [(uid, int(uid > regions["roi"]["last_uid"]), name)
            for uid, name in enumerate(calls) if name.startswith("vk")]
    return regions, rows


class SnapshotVerification(unittest.TestCase):
    def check(self, regions, rows, source=SOURCE):
        with patch.object(verifier, "csv_calls", side_effect={"src": source, "out": rows}.get):
            self.assertEqual(verifier.verify_regions(regions, "out"), len(rows))
            return verifier.verify_source_roi(regions, 2, "src", "out")

    def test_source_count_includes_the_acquire_in_either_region(self):
        for early in (False, True):
            with self.subTest(early=early):
                self.assertEqual(self.check(*fixture(early=early)), 5)

    def test_reject_missing_duplicate_or_misplaced_acquire(self):
        regions, rows = fixture(early=True)
        missing = [r for r in rows if r[2] != ACQUIRE]
        in_roi = (regions["roi"]["first_uid"] + 1, 0, ACQUIRE)
        for bad in (missing, sorted(rows + [in_roi]), sorted(missing + [in_roi])):
            with self.subTest(rows=bad), patch.object(verifier, "csv_calls", side_effect=[SOURCE, bad]):
                with self.assertRaisesRegex(ValueError, "acquire"):
                    verifier.verify_source_roi(regions, 2, "src", "out")
        with self.assertRaisesRegex(ValueError, "acquire"):
            self.check(regions, rows, [r for r in SOURCE if r[2] != ACQUIRE])

    def test_order_and_extra_visible_call(self):
        changed = [(u, f, {105: "vkQueueSubmit", 106: "vkCmdDraw"}.get(u, n)) for u, f, n in SOURCE]
        with self.assertRaisesRegex(ValueError, "order"):
            self.check(*fixture(), source=changed)
        with self.assertRaisesRegex(ValueError, "order"):
            self.check(*fixture(extra="vkQueueSubmit"))

    def test_moved_count_and_acquire_flag_must_explain_uid_span(self):
        for key, value in (("moved_records", 1), ("moved_records", True),
                           ("acquire_in_init", 0), ("acquire_in_init", True)):
            regions, rows = fixture()
            regions["setup"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.check(regions, rows)

    def test_idle_counts_checked_in_all_regions(self):
        for label in ("init", "roi", "frame_roi", "teardown"):
            for key in ("queue_wait_idle_count", "device_wait_idle_count"):
                regions, rows = fixture()
                regions[label][key] += 1
                with self.subTest(label=label, key=key), self.assertRaises(ValueError):
                    self.check(regions, rows)
        regions, rows = fixture()
        del regions["init"]["queue_wait_idle_count"]
        with self.assertRaisesRegex(ValueError, "queue_wait_idle_count"):
            self.check(regions, rows)

    def test_hoisted_roi_rejects_actual_idle_even_with_accurate_counts(self):
        for name in ("vkDeviceWaitIdle", "vkQueueWaitIdle"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                self.check(*fixture(extra=name))

    def test_fallback_and_legacy_keep_setup_and_relative_uids(self):
        regions, rows = fixture(hoisted=False)
        self.assertEqual(self.check(regions, rows), 5)
        del regions["setup"]
        for label in ("init", "roi", "frame_roi", "teardown"):
            del regions[label]["queue_wait_idle_count"], regions[label]["device_wait_idle_count"]
        self.assertEqual(self.check(regions, rows), 5)
        shifted = [(104 if u == 105 else u, f, n) for u, f, n in SOURCE]
        with self.assertRaisesRegex(ValueError, "source ROI calls"):
            self.check(regions, rows, shifted)
