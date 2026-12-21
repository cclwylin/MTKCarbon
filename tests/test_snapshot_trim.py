"""Direct Vulkan snapshot dispatch, checkpoint transfers and output UIDs."""

import argparse
import json
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import full_stream
import snapshot_state as state
import snapshot_trim as snap
import trim
from snapshot_vk import OPCODES
from writer import call, pack


class Dispatch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / 'renamed.pvrcbn'
        self.source.write_bytes(b'PK\x03\x04')
        self.output = self.source.with_name('frame.pvrcbn')
        self.parser = argparse.ArgumentParser()
        trim.register(self.parser.add_subparsers(required=True))

    def run_cli(self, *args):
        flags = ['trim', str(self.source), *args, '--gfx-root', '/missing', '-o', str(self.output)]
        options = self.parser.parse_args(flags)
        with redirect_stdout(StringIO()) as out:
            options.func(options)
        return json.loads(out.getvalue())

    def test_snapshot_without_external_replay_backend(self):
        data = pack('III', 5, 1, 0x30006)

        def native(source, work, output, name, frame, timeout):
            self.assertIsInstance(source, full_stream.WindowSnapshot)
            self.assertEqual((source.calls, frame, name), (data, 30, self.output.name))
            output.write_bytes(b'single')
            return dict(source_frames=60, frame_sha256=['hash'], regions={'roi': {}})

        with patch('full_stream._read', return_value=([data], {})), patch('trim.export_vk') as gfx, \
                patch('snapshot_trim.trim', side_effect=native):
            info = self.run_cli('--frame', '30')
            self.assertEqual(self.output.read_bytes(), b'single')
            self.assertEqual(json.loads(Path(info['sidecar']).read_text())['source']['frames'], 60)
            gfx.assert_not_called()

    def test_unsupported_inputs_never_fall_back_or_publish(self):
        data = pack('III', 5, 1, 0x30006)
        for calls, flags in (([data], ['--frame', '1']), ([data, data], ['--frame', '1']),
                             ([data], ['--frame', '1-2']), ([data], ['--frame', '1', '--draws', '0'])):
            with patch('full_stream._read', return_value=(calls, {})), patch('trim.export_vk') as gfx:
                with self.assertRaises(ValueError):
                    self.run_cli(*flags)
                gfx.assert_not_called()
                self.assertFalse(self.output.exists())
                self.assertFalse(self.output.with_suffix('.json').exists())


class Checkpoint(unittest.TestCase):
    def test_partial_cube_refresh_restores_untouched_shadow_faces(self):
        h = state.History()
        image = dict(format=125, usage=0x27, mipLevels=1, arrayLayers=6, samples=1,
                     extent=dict(width=512, height=512, depth=1))
        h.observe('vkCreateImage', dict(pImage=7, pCreateInfo=image), False)

        def transition(layer, count, layout, roi):
            region = dict(baseArrayLayer=layer, layerCount=count)
            barrier = dict(image=7, newLayout=layout, subresourceRange=region)
            h.observe('vkCmdPipelineBarrier', dict(pImageMemoryBarriers=[barrier]), roi)

        transition(0, 0xffffffff, 5, False)
        transition(0, 1, 3, True)
        transition(3, 2, 3, True)
        transition(3, 2, 5, True)
        for upload in (False, True):
            packets = list(h.transfers(upload))
            self.assertEqual((len(packets), h.size), (9, 3 * 512 * 512 * 4))
            for i, layer in enumerate((1, 2, 5)):
                before, copy, after = packets[3 * i:3 * i + 3]
                for barrier in (before, after):
                    self.assertEqual(struct.unpack_from('<5I', barrier, -20), (2, 0, 1, layer, 1))
                self.assertEqual(struct.unpack_from('<Q12I', copy, -56),
                                 (i * 512 * 512 * 4, 0, 0, 2, 0, layer, 1, 0, 0, 0, 512, 512, 1))
        for layer, count in ((0, 0), (5, 2), (6, 0xffffffff)):
            with self.assertRaisesRegex(ValueError, 'layer range'):
                transition(layer, count, 5, False)

    def test_storage_and_history_round_trip(self):
        h = state.History()
        h.observe('vkCreateBuffer', dict(pBuffer=7, pCreateInfo=dict(size=16, usage=0x33)), False)
        image = dict(format=125, usage=0x27, mipLevels=1, arrayLayers=1, samples=1,
                     extent=dict(width=16, height=8, depth=1))
        for token in (8, 9):
            h.observe('vkCreateImage', dict(pImage=token, pCreateInfo=image), False)
            h.observe('vkCmdPipelineBarrier',
                      dict(pImageMemoryBarriers=[dict(image=token, newLayout=5)]), False)
        h.observe('vkCmdPipelineBarrier', dict(pImageMemoryBarriers=[dict(image=9, newLayout=3)]), True)
        for upload in (False, True):
            packets = h.packets(4, 5, upload)
            ops = [snap.opcode(p) for p in packets]
            self.assertEqual(h.size, 256 + 16 * 8 * 4)
            self.assertEqual(ops.count(OPCODES['vkCmdCopyBuffer']), 1)
            self.assertEqual(ops.count(OPCODES['vkCmdFillBuffer']), int(not upload))
            self.assertEqual(ops.count(OPCODES['MappedWrite']), int(upload))
            self.assertEqual(ops.count(OPCODES['vkCmdCopyBufferToImage']), int(upload))
            self.assertEqual(ops.count(OPCODES['vkCmdCopyImageToBuffer']), int(not upload))
            self.assertEqual(ops.count(OPCODES['vkCmdPipelineBarrier']), 4)
            self.assertEqual(ops[-1], OPCODES['vkFreeMemory'])

    def test_invalid_transfer_and_destroyed_buffer(self):
        h = state.History()
        h.observe('vkCreateBuffer', dict(pBuffer=7, pCreateInfo=dict(size=16, usage=0x20)), False)
        with self.assertRaisesRegex(ValueError, 'two-way'):
            h.packets(4, 5, False)
        h.observe('vkDestroyBuffer', dict(buffer=7), False)
        self.assertEqual(h.packets(4, 5, False), [])

    def test_external_records_follow_output_uids_and_align_next_only(self):
        record = call(0x20003, 'QQQ', 7, 0, (1 << 64) - 1)
        stream = SimpleNamespace(
            header=lambda: [call(0, ''), call(0x20000, ''), call(2, '')],
            init=[(call(11, ''), None), (record, pack('I', 3) + b'123')],
            history=state.History(), device=8, queue=9, order=None,
            roi=[(record, pack('I', 1) + b'4'), (call(157, ''), None)], close=[call(1, '')],
        )
        with tempfile.TemporaryDirectory() as tmp, patch('full.write'):
            folder = Path(tmp)
            names, start = snap._write(stream, folder, folder / 'out.pvrcbn', 'out.pvrcbn', None)
            self.assertEqual(start, 6)
            self.assertEqual(names[start + 1], 'vkQueuePresentKHR')
            self.assertEqual((folder / 'trim.data').read_bytes(),
                             pack('II', 5, 3) + b'123\0' + pack('II', 6, 1) + b'4')

    def test_semaphore_submit_encodes_only_a_wait_or_signal(self):
        for wait, signal in ((2, 0), (0, 3)):
            packet = snap._sync(99, wait=wait, signal=signal)
            self.assertEqual(snap.opcode(packet), OPCODES['vkQueueSubmit'])
            self.assertEqual(struct.unpack_from('<Q', packet, 4)[0], 99)
            self.assertEqual(struct.unpack_from('<I', packet, 44)[0], int(bool(wait)))
            self.assertEqual(packet[-12:], bytes(12))
