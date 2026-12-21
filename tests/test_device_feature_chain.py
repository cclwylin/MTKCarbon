"""Exercise the generated Vulkan device feature codecs without a GPU or a capture."""

import os
from pathlib import Path
import runpy
import shlex
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from snapshot_vk import registry_path


NATIVE = Path(__file__).resolve().parents[1] / "native"
CREATE_DEVICE = 0x0400000B
MARKER = 0xEFFFFFFF
OMITTED = (1000135009, 1000318006, 1000657000, 1000616000, 1000678000)


def node(tag, rest, *values):
    # Pointer token, sType, nested pNext, then this node's scalar fields.
    return struct.pack("<QI", 1, tag) + rest + struct.pack(f"<{len(values)}I", *values)


def compile_probe(generator, body, binary):
    generated = subprocess.check_output(
        [sys.executable, "-B", NATIVE / generator, registry_path()], text=True)
    if generator == "gen_player.py":
        # The unpackers precede the submission loop. Leave Vulkan execution
        # and main out of this decoder-only translation unit.
        generated = generated.split("static void replay(Stream&", 1)[0]
    subprocess.run([
        *shlex.split(os.getenv("CXX", "c++")), *shlex.split(os.getenv("CPPFLAGS", "")),
        "-std=c++17", "-I", NATIVE, "-x", "c++", "-", "-o", binary,
    ], input=generated + body, text=True, check=True)


class DeviceFeatureChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.calls = Path(tmp.name) / "calls"
        cls.binary = Path(tmp.name) / "decoder"
        compile_probe("gen_player.py", r"""
int main(int, char **argv) {
    try {
        Stream s(argv[1], argv[1]);
        s.op = s.get<uint32_t>();
        auto p = static_cast<VkBaseOutStructure *>(read_chain(s));
        s.require(!s.depth && s.position == s.code.size(), "incomplete chain");
        for (; p; p = p->pNext) {
            printf("%u ", unsigned(p->sType));
            if (p->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BLEND_OPERATION_ADVANCED_FEATURES_EXT)
                printf("%u ", reinterpret_cast<VkPhysicalDeviceBlendOperationAdvancedFeaturesEXT *>(p)
                                ->advancedBlendCoherentOperations);
        }
        return 0;
    } catch (const std::runtime_error &e) {
        fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
""", cls.binary)

    def decode(self, chain, *, op=CREATE_DEVICE, error=None):
        self.calls.write_bytes(struct.pack("<I", op) + chain)
        result = subprocess.run([self.binary, self.calls], capture_output=True, text=True)
        self.assertEqual(result.returncode, int(error is not None), result.stderr)
        if error:
            self.assertIn(error, result.stderr)
        return [int(word) for word in result.stdout.split()]

    def test_omitted_nodes_keep_following_features_and_outer_values(self):
        # Robustness2 and SwapchainMaintenance1 are EXT aliases in newer XML.
        chain = node(1000286000, node(1000275000, bytes(8), 1), 0, 1, 0)
        for tag in OMITTED:
            chain = node(MARKER, chain, tag)
        chain = node(1000148000, chain, 1)
        self.assertEqual(self.decode(chain), [1000148000, 1, 1000286000, 1000275000])
        self.assertEqual(self.decode(node(MARKER, bytes(8), OMITTED[0])), [])

    def test_marker_requires_a_device_create_and_an_exact_known_tail(self):
        marker = node(MARKER, bytes(8), OMITTED[0])
        self.decode(marker, op=0x04000000, error="unexpected device feature marker")
        self.decode(marker[:-1], error="unexpected EOF")
        self.decode(node(MARKER, bytes(8), 1000148000), error="unknown omitted device feature")
        self.decode(node(MARKER, node(0xBAD, bytes(8)), OMITTED[1]), error="unhandled pNext")

    def test_omitted_nodes_obey_the_normal_depth_limit(self):
        chain = bytes(8)
        for _ in range(128):
            chain = node(MARKER, chain, OMITTED[0])
        self.decode(chain, error="extension chain too deep")

    def test_recording_preserves_values_except_in_vendor_compatibility_mode(self):
        if not ET.parse(registry_path()).findall("types/type[@name='VkPhysicalDeviceDescriptorHeapFeaturesEXT']"):
            self.skipTest("SDK predates VK_EXT_descriptor_heap")
        recorder = self.binary.with_name("recorder")
        compile_probe("gen_full.py", r"""
int main() {
    VkPhysicalDeviceBlendOperationAdvancedFeaturesEXT blend{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BLEND_OPERATION_ADVANCED_FEATURES_EXT, nullptr, VK_TRUE};
    VkPhysicalDeviceDescriptorHeapFeaturesEXT heap{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_HEAP_FEATURES_EXT, &blend, VK_TRUE, VK_FALSE};
    Event e;
    chain(e, &heap);
}
""", recorder)
        for compat in (False, True):
            log = recorder.with_suffix(f".{int(compat)}")
            env = dict(os.environ, MTK_FULL_LOG=str(log))
            env.pop("MTK_FULL_PVR_2026_R2", None)
            if compat:
                env["MTK_FULL_PVR_2026_R2"] = "1"
            subprocess.run([recorder], check=True, env=env)
            data = bytearray(log.read_bytes())
            for offset in (0, 12):
                self.assertNotEqual(struct.unpack_from("<Q", data, offset)[0], 0)
                struct.pack_into("<Q", data, offset, 1)
            tail = node(1000148000, bytes(8), 1)
            expected = node(MARKER, tail, OMITTED[0]) if compat else node(OMITTED[0], tail, 1, 0)
            self.assertEqual(data, expected)
            self.assertEqual(self.decode(data), ([] if compat else [OMITTED[0]]) + [1000148000, 1])


class DeviceManifestTests(unittest.TestCase):
    def test_split_version_features_are_linked_only_for_vulkan(self):
        with patch.object(sys, "argv", ["gen_full.py", str(registry_path())]):
            generator = runpy.run_path(str(NATIVE / "gen_full.py"))
        # Give the older registry the same split as the newer SDK. Test the
        # resulting manifest data, independent of emitted C++ formatting.
        root = generator["root"].getroot()
        root.clear()
        for section, api, name in (
            ("BASE", "vulkan,vulkansc", "VkPhysicalDeviceVulkan14Features"),
            ("COMPUTE", "vulkan", "VkPhysicalDeviceVulkan14Properties"),
            ("GRAPHICS", "vulkan", "VkPhysicalDeviceDynamicRenderingLocalReadFeatures"),
            ("SC", "vulkansc", "VkPhysicalDeviceVulkan13Features"),
        ):
            feature = ET.SubElement(root, "feature", name=f"VK_{section}_VERSION_1_4", api=api, number="1.4")
            ET.SubElement(ET.SubElement(feature, "require"), "type", name=name)
        condition = {"api >= VK_API_VERSION_1_4"}
        self.assertEqual(generator["manifest_nodes"](), {
            "VkPhysicalDeviceVulkan14Features": ("features", condition),
            "VkPhysicalDeviceVulkan14Properties": ("properties", condition),
            "VkPhysicalDeviceDynamicRenderingLocalReadFeatures": ("features", condition),
        })
