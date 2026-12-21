"""Vulkan last-present readback, without a Vulkan device."""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import full
import full_stream


class LastPresentTests(unittest.TestCase):
    def replay(self, pixels, *, last_only=False, snapshot=False):
        files = Path("calls"), Path("data")
        prepared = full_stream.WindowSnapshot(b"", {}) if snapshot else files

        def player(argv, *, check, env):
            self.assertTrue(check)
            self.assertEqual(argv, [full.ROOT / "native/mtk-full", *files])
            self.assertEqual(env["MTK_RGBA_FRAMES"], "1" if snapshot else "3")
            self.assertEqual(env["MTK_RGBA_LAST_ONLY"], "1" if last_only and not snapshot else "0")
            Path(env["MTK_RGBA_EXTENT"]).write_text("1 1")
            Path(env["MTK_RGBA"]).write_bytes(pixels)

        with patch("full_stream.prepare", return_value=prepared) as prepare, \
                patch("snapshot_trim.prepare_last_only", return_value=files) as normalize, \
                patch("full.subprocess.run", side_effect=player):
            result = full.play_with_extent(Path("sample.pvrcbn"), 3, last_only=last_only)
            self.assertEqual(prepare.call_args.kwargs["detect_snapshot"], last_only)
            if snapshot:
                normalize.assert_called_once_with(prepared, prepare.call_args.args[1], 3, report=None)
            else:
                normalize.assert_not_called()
            return result

    def test_expected_present_count_and_output_length_are_independent(self):
        self.assertEqual(self.replay(b"last", last_only=True), (b"last", 1, 1))
        with self.assertRaisesRegex(ValueError, "capture length"):
            self.replay(b"11112222last", last_only=True)

    @patch.dict(os.environ, MTK_RGBA_LAST_ONLY="1")
    def test_default_keeps_every_frame_even_with_inherited_setting(self):
        self.assertEqual(self.replay(b"11112222last"), (b"11112222last", 1, 1))
        with self.assertRaisesRegex(ValueError, "capture length"):
            self.replay(b"last")

    def test_window_snapshot_adapter_checks_original_count_and_emits_one_present(self):
        self.assertEqual(self.replay(b"last", last_only=True, snapshot=True), (b"last", 1, 1))

    def test_layer_forwards_earlier_presents_with_original_waits(self):
        # Simulate a failure at the first readback operation. No copies or
        # synchronization objects are needed to check when this happens.
        source = r"""
#include "capture.cpp"
#include <cassert>
static unsigned forwards, reads;
static VkSemaphore waitToken = VkSemaphore(1);
int main() {
    VkSwapchainKHR chain = VkSwapchainKHR(2);
    supported = true;
    swaps[chain] = {{1,1}, VK_FORMAT_R8G8B8A8_UNORM, true};
    nextQueuePresentKHR = [](VkQueue, const VkPresentInfoKHR* info) {
        assert(info->waitSemaphoreCount == 1 && info->pWaitSemaphores == &waitToken);
        return ++forwards == 1 ? VK_SUBOPTIMAL_KHR : VK_SUCCESS;
    };
    nextGetSwapchainImagesKHR = [](VkDevice, VkSwapchainKHR, uint32_t*, VkImage*) {
        ++reads;
        return VK_ERROR_DEVICE_LOST;
    };
    VkPresentInfoKHR info{};
    info.waitSemaphoreCount = info.swapchainCount = 1;
    info.pWaitSemaphores = &waitToken;
    info.pSwapchains = &chain;
    for (unsigned i = 1; i <= 4; ++i) {
        const auto result = QueuePresentKHR(VK_NULL_HANDLE, &info);
        assert(result == (i == 1 ? VK_SUBOPTIMAL_KHR : VK_SUCCESS));
        assert(forwards == i && reads == unsigned(i >= 3));
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "present"
            subprocess.run([
                *shlex.split(os.getenv("CXX", "c++")), *shlex.split(os.getenv("CPPFLAGS", "")),
                "-std=c++17", "-UNDEBUG", "-I", full.RGBA, "-x", "c++", "-", "-o", exe,
            ], input=source, text=True, check=True)
            env = dict(os.environ, MTK_RGBA_FRAMES="3", MTK_RGBA_LAST_ONLY="1",
                       MTK_RGBA=str(Path(tmp) / "test.rgba"))
            subprocess.run([exe], check=True, env=env, stderr=subprocess.PIPE)
