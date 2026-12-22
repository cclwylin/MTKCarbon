"""Test MTK-only playback routing without invoking a Vulkan driver."""
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import vk_groups as vk
from vk_all_cross import isolated


LAYOUT = ("dEQP-VK.binding_model.descriptor_combination.basic."
          "descriptor_buffer_and_legacy_descriptor_in_command_buffer")
FD = "dEQP-VK.api.external.memory.opaque_fd.dedicated.host_visible.dup"
CONTROL = "dEQP-VK.binding_model.descriptor_buffer.traditional_buffer.push_descriptor.compute_comp_sets1_push_set0"
INLINE = "dEQP-VK.binding_model.descriptorset_random.sets4.dynindexed.iublimitlow.comp.1"
MARKER = "MTKCarbon: inline uniform template payload\n"
PAYLOAD = struct.pack("<QI", 4, 17)


class LocalProbe(unittest.TestCase):
    def simulate(self, names, *, opcode="0400021d", marker="", outputs=None, error="", extra="", enabled=True,
                 initialize_lvp=False):
        """Exercise real QPA parsing, range comparisons and direction decisions."""
        tags = []
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            args = SimpleNamespace(out=work, data=work / "data", deqp=work / "deqp",
                                   pvr=work / "pvr", timeout=30)

            def invoke(command, *, env, stdout, **kwargs):
                if initialize_lvp:
                    self.assertEqual(env["LVP_POISON_MEMORY"], "true")
                raw = Path(env["MTK_CS_READBACK"])
                tag = raw.stem
                tags.append(tag)
                if tag in ("native", "mtk", "pvr"):
                    cases = (work / (tag + ".list")).read_text().splitlines()
                    qpa = ["#sessionInfo releaseName " + vk.REV]
                    idx = []
                    for name in cases:
                        stdout.write(f"Test case '{name}'..\n".encode())
                        idx.append(f"{stdout.tell()} 1")
                        qpa += ["#beginTestCaseResult " + name, '<Result StatusCode="Pass">']
                    (work / (tag + ".qpa")).write_text("\n".join(qpa + ["#endSession"]))
                    Path(env["MTK_CS_OFFSETS"]).write_text("\n".join(idx))
                if tag == "mtkself":
                    self.assertEqual(command[3:], ["--offscreen"])
                    self.assertEqual(env["MTK_VERBOSE"], "1")
                    stdout.write(f"0 @0 {opcode}\n{marker}MTKCarbon: replayed 1 records, 0 presents\n".encode())
                if tag == "mtkplay":
                    expected = ["--deqp-batch", str(len(names))] if len(names) > 1 else ["--offscreen"]
                    self.assertEqual(command[3:], expected)
                if tag == "pvrplay":
                    stdout.write(b"File loading has finished (0 errors, 0 warnings)\nPVRCarbon|Finished\n")
                    if error:
                        stdout.write((f"PVRCarbon|ERROR: Failed to play {error} (Frame 0 Call 7): 'Unimplemented'\n"
                                      "PVRCarbon|ERROR: Failed to playback call '7' (Unimplemented)\n"
                                      + extra).encode())
                        return SimpleNamespace(returncode=1)
                raw.write_bytes((outputs or {}).get(tag, PAYLOAD * len(names)))
                return SimpleNamespace(returncode=0)

            with patch.object(vk.subprocess, "run", invoke), patch.object(vk.full, "write"), \
                    patch.object(vk.full_stream, "prepare", return_value=("calls", "data")):
                return vk.probe(args, work, names, mtk_only=enabled, initialize_lvp=initialize_lvp), tags

    def test_initialized_random_descriptors_compare_every_byte_in_all_five_processes(self):
        first = INLINE.replace("iublimitlow", "noiub")
        names = [first, first + "0"]
        rows, tags = self.simulate(names, initialize_lvp=True)
        self.assertEqual(tags, ["native", "pvr", "mtkplay", "mtk", "pvrplay"])
        self.assertEqual([(r["status"], r["LVP_POISON_MEMORY"]) for r in rows], [("pass", "true")] * 2)
        altered = PAYLOAD * 2
        rows, _ = self.simulate(names, initialize_lvp=True,
                                outputs={"mtkplay": altered[:-1] + bytes([altered[-1] ^ 1])})
        self.assertEqual([r["status"] for r in rows], ["pass", "failed"])
        for invalid in ([first], [first, FD], [CONTROL, LAYOUT]):
            with self.assertRaisesRegex(ValueError, "random descriptor batch"):
                self.simulate(invalid, initialize_lvp=True)

    def test_known_commands_only_run_native_capture_and_mtk_replay(self):
        for name, op, command in ((LAYOUT, "0400021d", "vkGetDescriptorSetLayoutSizeEXT"),
                                  (FD, "040000d3", "vkGetMemoryFdKHR")):
            (row,), tags = self.simulate([name], opcode=op)
            self.assertEqual(tags, ["native", "mtk", "mtkself"])
            self.assertEqual(row["vendor_unimplemented"], command)
            self.assertEqual(row["status"], "mtk_only")
            self.assertEqual(row["native_sha256"], row["mtk_capture_sha256"])
            self.assertEqual(row["native_sha256"], row["mtk_self"]["replay_sha256"])
            self.assertNotIn("pvr_to_mtk", row)
            self.assertNotIn("mtk_to_pvr", row)

    def test_inline_uniform_template_marker_must_belong_to_update(self):
        self.assertTrue(isolated(INLINE))
        (row,), tags = self.simulate([INLINE], opcode="04000120", marker=MARKER)
        self.assertEqual(tags, ["native", "mtk", "mtkself"])
        self.assertEqual(row["vendor_unimplemented"], "vkUpdateDescriptorSetWithTemplate")
        self.assertEqual(row["status"], "mtk_only")
        self.assertIs(row["inline_template"], True)
        self.assertEqual(row["native_sha256"], row["mtk_capture_sha256"])
        self.assertEqual(row["native_sha256"], row["mtk_self"]["replay_sha256"])
        for op, marker in (("04000120", ""), ("04000120", "prefix " + MARKER), ("04000001", MARKER)):
            (row,), tags = self.simulate([INLINE], opcode=op, marker=marker)
            self.assertEqual(row["status"], "pass")
            self.assertNotIn("inline_template", row)
            self.assertIn("pvrplay", tags)
            self.assertIn("mtkplay", tags)
        text = "0 @0 04000120\n1 @4 04000001\n" + MARKER + "MTKCarbon: replayed 2 records, 0 presents\n"
        self.assertFalse(vk.replayed_command(text, "vkUpdateDescriptorSetWithTemplate"))

    def test_inline_routing_is_scoped_and_preserves_errors(self):
        for case in (INLINE.replace(".iublimitlow", ".noiub"), INLINE.replace("descriptorset_random", "other"),
                     INLINE.replace(".comp.", ".ahit."), INLINE.replace(".iublimitlow.", ".iublimitbad.")):
            self.assertEqual(isolated(case), ".descriptorset_random." in case)
            (row,), tags = self.simulate([case], opcode="04000120", marker=MARKER)
            self.assertEqual(row["status"], "pass")
            self.assertNotIn("mtkself", tags)
        (row,), _ = self.simulate([INLINE], opcode="04000120", marker=MARKER, outputs={"mtkself": b""})
        self.assertEqual(row["status"], "cross_error")
        self.assertNotIn("inline_template", row)
        (row,), _ = self.simulate([INLINE], opcode="04000120", error="vkUpdateDescriptorSetWithTemplate")
        self.assertEqual(row["status"], "cross_error")
        self.assertNotIn("mtk_self", row)

    def test_missing_command_still_requires_both_directions(self):
        (row,), tags = self.simulate([LAYOUT], opcode="04000001")
        self.assertEqual(row["status"], "pass")
        self.assertIn("pvrplay", tags)
        self.assertIn("mtkplay", tags)
        self.assertNotIn("mtk_self", row)

    def test_control_batch_and_disabled_mode_stay_bidirectional(self):
        for names, enabled in (([CONTROL], True), ([LAYOUT, FD], True), ([LAYOUT], False)):
            rows, tags = self.simulate(names, enabled=enabled)
            self.assertEqual(tags, ["native", "pvr", "mtkplay", "mtk", "pvrplay"])
            self.assertTrue(all(row["status"] == "pass" for row in rows))

    def test_changed_capture_or_replay_and_extra_ranges_are_failures(self):
        for tag in ("mtk", "mtkself"):
            for output in (PAYLOAD[:-1] + b"\xff", PAYLOAD * 2, b""):
                (row,), _ = self.simulate([FD], opcode="040000d3", outputs={tag: output})
                self.assertEqual(row["status"], "cross_error")
                self.assertNotIn("mtk_self", row)

    def test_only_precise_new_diagnostics_with_successful_first_direction(self):
        command = "vkGetDescriptorSetLayoutSizeEXT"
        (row,), _ = self.simulate([CONTROL], error=command)
        self.assertEqual(row["status"], "mtk_only")
        for options in (dict(extra="PVRCarbon|ERROR: unrelated\n"), dict(opcode="04000001"),
                        dict(outputs={"mtkplay": PAYLOAD[:-1] + b"\xff"}), dict(error="vkDifferentCommand")):
            (row,), _ = self.simulate([CONTROL], **{"error": command, **options})
            self.assertEqual(row["status"], "failed")
        rows, tags = self.simulate([CONTROL, LAYOUT], error=command)
        self.assertNotIn("mtkself", tags)
        self.assertTrue(all(row["status"] == "failed" for row in rows))

    def test_incomplete_replay_log_does_not_prove_an_opcode(self):
        for text in ("0 @18 0400021d\n", "1 @18 0400021d\nMTKCarbon: replayed 1 records, 0 presents\n",
                     "0 @18 0400021d\nMTKCarbon: replayed 2 records, 0 presents\n"):
            with self.assertRaises(ValueError):
                vk.replayed_command(text, "vkGetDescriptorSetLayoutSizeEXT")
