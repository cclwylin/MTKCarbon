"""Device lifetime checks for normalized, complete Vulkan snapshot packets."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from snapshot_cleanup import device_cleanup
from snapshot_vk import OPCODES, registry_path
from writer import DEVICE, PTR, buffer_records, call, pack


def cleanup(*packets):
    return device_cleanup([(p, None) for p in packets], DEVICE)


def create(kind, handle):
    # Only the validated packet's device and output tail matter here.
    return call(OPCODES['vkCreate' + kind], 'QQQQiQ', DEVICE, PTR, 0, PTR, 0, handle)


def destroy(kind, handle):
    return call(OPCODES['vkDestroy' + kind], 'QQQ', DEVICE, handle, 0)


def pipelines(kind, *handles):
    return (call(OPCODES['vkCreate' + kind + 'Pipelines'], 'QQIQQ', DEVICE, 3,
                 len(handles), PTR, len(handles))
            + bytes(84) + pack('QQiQ', 0, PTR, 0, len(handles))
            + pack(f'{len(handles)}Q', *handles))


class SnapshotCleanup(unittest.TestCase):
    @unittest.skipUnless(registry_path().is_file(), 'Vulkan registry vk.xml unavailable')
    def test_cleanup_after_final_wait_only_on_last_only_path(self):
        from snapshot_trim import Stream, prepare_last_only
        from test_snapshot_last_only import two_frames

        snapshot, (acquire, *_, present) = two_frames()
        setup = b''.join(buffer_records(15, 30, 32)) + call(23, 'QQQQIQiQ', 15, 31, 0, 32, 0, PTR, 0, 77)
        snapshot.calls = snapshot.calls.replace(acquire, setup + acquire, 1)
        idle = call(20, 'Qi', 15, 0)
        cleanup_calls = (call(51, 'QQQ', 15, 30, 0) + call(24, 'QQ', 15, 31)
                         + call(22, 'QQQ', 15, 31, 0))
        swapchain = call(0x9A, 'QQQ', 15, 18, 0)
        standard = Stream(snapshot.calls)
        standard.decode(snapshot.records, 1)
        self.assertEqual(standard.close[:2], [idle, swapchain])
        with TemporaryDirectory() as folder:
            calls, _ = prepare_last_only(snapshot, Path(folder), 2)
            self.assertIn(present + idle + cleanup_calls + swapchain, calls.read_bytes())

    def test_pools_own_children_and_swapchain_owns_its_images(self):
        commands = call(88, 'QQIQQIIQIQQ', DEVICE, PTR, 40, 0, 12, 0, 1, PTR, 0, 1, 20)
        images = call(0x9B, 'QQQQiI4Q', DEVICE, 11, PTR, PTR, 0, 3, 3, 40, 41, 42)
        sets = call(OPCODES['vkAllocateDescriptorSets'], 'QQi3Q', DEVICE, PTR, 0, 2, 28, 29)
        result = cleanup(
            create('Image', 10), images, create('ImageView', 15),
            create('RenderPass', 14), create('Framebuffer', 13),
            create('DescriptorPool', 17), sets, create('CommandPool', 12), commands,
        )
        self.assertEqual(result, [
            destroy('CommandPool', 12), destroy('DescriptorPool', 17),
            destroy('Framebuffer', 13), destroy('RenderPass', 14),
            destroy('ImageView', 15), destroy('Image', 10),
        ])

    def test_release_pipeline_arrays_and_layout_dependencies(self):
        result = cleanup(
            create('PipelineCache', 3), create('Sampler', 8),
            create('DescriptorSetLayout', 9), create('PipelineLayout', 11),
            create('ShaderModule', 14), pipelines('Graphics', 30, 31),
            pipelines('Compute', 32), destroy('ShaderModule', 14),
        )
        self.assertEqual(result, [
            destroy('Pipeline', 30), destroy('Pipeline', 31), destroy('Pipeline', 32),
            destroy('PipelineCache', 3), destroy('PipelineLayout', 11),
            destroy('DescriptorSetLayout', 9), destroy('Sampler', 8),
        ])

    def test_released_staging_handles_can_be_reused_and_unmap_only_once(self):
        handle = (1 << 64) - (1 << 32) - 1
        records = list(buffer_records(DEVICE, handle, 32))
        memory = handle + 1
        mapping = call(23, 'QQQQIQiQ', DEVICE, memory, 0, 32, 0, PTR, 0, 77)
        unmap = call(24, 'QQ', DEVICE, memory)
        free = call(22, 'QQQ', DEVICE, memory, 0)
        release = destroy('Buffer', handle)
        self.assertEqual(cleanup(*records, mapping, unmap), [release, free])
        self.assertEqual(cleanup(*records, mapping, release, free), [])
        self.assertEqual(cleanup(*records, mapping, unmap, release, free,
                                 *records, mapping), [release, unmap, free])

    def test_do_not_inspect_opaque_payloads_or_emit_additional_work(self):
        hidden = create('Fence', 70)
        reference = [(call(0x20003, 'QQQ', 99, 0, (1 << 64) - 1), hidden),
                     (call(0x6a, 'QIIII', 17, 3, 1, 0, 0), None),
                     (create('Semaphore', 80), None)]
        self.assertEqual(device_cleanup(reference, DEVICE), [destroy('Semaphore', 80)])

    def test_reject_ambiguous_lifetimes_and_invalid_pipeline_counts(self):
        cases = [
            (create('Fence', 10), create('Buffer', 10) + bytes(8)),
            (destroy('Buffer', 10),),
            (call(24, 'QQ', DEVICE, 10),),
            (call(24, 'QQ', DEVICE + 1, 10),),
            (pipelines('Graphics', 30, 31)[:-24] + pack('3Q', 1, 30, 31),),
        ]
        for packets in cases:
            with self.subTest(packets=packets), self.assertRaises(ValueError):
                cleanup(*packets)
