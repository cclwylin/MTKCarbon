"""Exercise GLES thread merging, attachment indexing and buffer checkpoints without a GPU."""

import ctypes as C
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

import full_stream
from gles_record import CONTEXT, DISPLAY, OK, PTR, SURFACE, egl, metadata, pack, setup
from gles_trim import FrameIndex, _checkpoint, trim
from writer import field


class Pixel:
    """A dispatch replaces the pixel. An empty draw leaves it unchanged."""

    context = pack_read = None

    def start(self, width, height, version, config):
        self.width, self.height, self.context = width, height, True
        self.bindings = {}
        self.color = bytes(4)

    def close(self):
        self.context = None

    def check(self):
        if not self.context:
            raise AssertionError("GL call outside context")

    def fn(self, name, fmt):
        if name != "glDispatchCompute":
            raise AssertionError(name)
        return self.dispatch

    def dispatch(self, x, y, z):
        self.color = bytes((x, y, z, 255))

    def read(self, *args):
        return self.color

    swap = read


SETUP = setup(1, 1, 3, b"".join(pack("II", key, 8) for key in range(0x3021, 0x3025)))
BIND = egl(16, "QQQQII", DISPLAY, SURFACE, SURFACE, CONTEXT, OK, 1)
RELEASE = egl(16, "QQQQII", DISPLAY, 0, 0, 0, OK, 1)
SWAP = egl(20, "QQII", DISPLAY, SURFACE, OK, 1)
DESTROY = (
    egl(6, "QQII", DISPLAY, CONTEXT, OK, 1)
    + egl(7, "QQII", DISPLAY, SURFACE, OK, 1)
    + egl(21, "QII", DISPLAY, OK, 1)
)
EXTERNAL = pack("Q", 2**64 - 1)
STRING = pack("IIQQ", 0x02000047, 0x1F00, 0, PTR) + EXTERNAL
READ = pack("7IQQ", 0x0200005C, 0, 0, 1, 1, 0x1908, 0x1401, PTR, 0)
DRAW = pack("4IQQ", 0x02000028, 4, 0, 0, 0, 0)
FIRST = pack("4IQ", 0x020000FC, 1, 1, 1, 0)
SECOND = pack("4IQ", 0x020000FC, 2, 1, 1, 0)


def block(data):
    return pack("I", len(data)) + data


class GLESBlockTests(unittest.TestCase):
    header = metadata()[:12] + field(2, field(1, pack("Q", 42)))
    prefix = bytes((2 << 20) - 20) + pack("4I", 0x0200008C, 13, 4, 0x1406)
    suffix = pack("IQQ", 128, 32, 0)

    def test_split_vertex_normalized_preserves_stride_and_following_packet(self):
        for value in (b"\0", b"\1"):
            first = self.prefix + value
            part = self.header + block(first) + block(self.suffix + SWAP)
            tid, code = full_stream._calls(part, False, gles=True)
            self.assertEqual(tid, pack("Q", 42))
            self.assertEqual(code, first + bytes(3) + self.suffix + SWAP)
            with self.assertRaisesRegex(ValueError, "invalid worker thread block"):
                full_stream._calls(part, False)

    def test_reject_unrelated_or_truncated_unaligned_workers(self):
        first = self.prefix + b"\0"
        for payload in (block(first), block(first) + block(self.suffix[:-4]),
                        block(first[4:]) + block(self.suffix),
                        block(self.prefix + b"\2") + block(self.suffix),
                        block(bytes(len(first))) + block(self.suffix)):
            with self.assertRaisesRegex(ValueError, "invalid worker thread block"):
                full_stream._calls(self.header + payload, False, gles=True)

    def test_unmap_result_at_primary_block_end(self):
        first = bytes((2 << 20) - 28) + pack("IIQQB", 0x02000311, 0x8C8E, 0, 0, 1)
        bind = pack("IIIQ", 0x02000093, 0x8E22, 1, 0)
        part = metadata() + block(first) + block(bind) + block(SWAP)
        expected = first + bytes(3) + bind + SWAP
        with TemporaryDirectory() as root:
            raw = Path(root) / "0.calls.pvrcbn.part"
            raw.write_bytes(part)
            trace = Path(root) / "feedback.pvrcbn"
            with ZipFile(trace, "w") as archive:
                archive.writestr(raw.name, part)
            for path in (raw, trace):
                with self.subTest(path=path.name):
                    self.assertEqual(full_stream._read(path, gles=True), ([expected], {}))
                    with self.assertRaisesRegex(ValueError, "invalid or truncated calls block"):
                        full_stream._read(path)

    def test_reject_invalid_unmap_splits(self):
        prefix = bytes((2 << 20) - 28)
        unmap = pack("IIQQB", 0x02000311, 0x8C8E, 0, 0, 1)
        bind = pack("IIIQ", 0x02000093, 0x8E22, 1, 0)
        first = block(prefix + unmap)
        for payload in (first, first + block(bind)[:-1], first + block(bind[:16]),
                        first + block(bytes(20)), block(prefix[4:] + unmap) + block(bind),
                        block(prefix + unmap[:-1] + b"\0") + block(bind),
                        block(prefix + pack("IIQQB", 0x02000311, 0x8C8E, 0, 1, 1)) + block(bind),
                        block(prefix + pack("IIQQB", 0x02000311, 0x8892, 0, 0, 1)) + block(bind)):
            with self.assertRaisesRegex(ValueError, "invalid or truncated calls block"):
                full_stream._calls(metadata() + payload, True, gles=True)


COPY_READ = 0x8F36
FEEDBACK = 0x8C8E
STORAGE = 0x90D2


class GLESCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.ctx = Mock(buffers={2: 102, 7: 107, 9: 109}, buffer_sizes={2: 5, 7: 4},
                        bindings={COPY_READ: 9}, mapped={}, pack_read=None)
        self.ctx.fn = lambda name, *signature: getattr(self.ctx, name)
        self.ctx.glMapBufferRange.side_effect = (
            C.create_string_buffer(b"a\0cde"), C.create_string_buffer(b"wxyz"))
        self.ctx.glUnmapBuffer.return_value = True

    def test_checkpoint_reads_driver_names_but_replays_capture_names(self):
        # Exactly nine bytes fit, excluding packet headers and alignment.
        data, count, size = _checkpoint(self.ctx, {7: FEEDBACK, 2: STORAGE}, 9)
        self.assertEqual((count, size), (5, 9))
        self.assertEqual(self.ctx.mock_calls, [
            call.glMemoryBarrier(0x200),
            call.glBindBuffer(COPY_READ, 102),
            call.glMapBufferRange(COPY_READ, 0, 5, 1),
            call.glUnmapBuffer(COPY_READ),
            call.glBindBuffer(COPY_READ, 107),
            call.glMapBufferRange(COPY_READ, 0, 4, 1),
            call.glUnmapBuffer(COPY_READ),
            call.glBindBuffer(COPY_READ, 109),
            call.check(),
        ])
        self.assertEqual(data, (
            pack("IIIQ", 0x02000003, COPY_READ, 2, 0)
            + pack("IIQQQQ", 0x0200000D, COPY_READ, 0, 5, 1, 5)
            + b"a\0cde" + bytes(3) + bytes(8)
            + pack("IIIQ", 0x02000003, COPY_READ, 7, 0)
            + pack("IIQQQQ", 0x0200000D, COPY_READ, 0, 4, 1, 4)
            + b"wxyz" + bytes(8)
            + pack("IIIQ", 0x02000003, COPY_READ, 9, 0)
        ))

    def test_feedback_only_restores_unbound_copy_read_without_memory_barrier(self):
        self.ctx.bindings.clear()
        data, count, size = _checkpoint(self.ctx, {2: FEEDBACK}, 5)
        self.assertEqual((count, size), (3, 5))
        self.ctx.glMemoryBarrier.assert_not_called()
        self.ctx.glBindBuffer.assert_called_with(COPY_READ, 0)
        self.assertTrue(data.endswith(pack("IIIQ", 0x02000003, COPY_READ, 0, 0)))

    def test_over_budget_or_busy_context_skips_checkpoint_before_gl_calls(self):
        targets = {2: STORAGE, 7: FEEDBACK}
        self.assertIsNone(_checkpoint(self.ctx, targets, 8))
        self.ctx.mapped = {2: True}
        self.assertIsNone(_checkpoint(self.ctx, targets, 9))
        self.ctx.mapped.clear()
        self.ctx.pack_read = True
        self.assertIsNone(_checkpoint(self.ctx, targets, 9))
        self.assertEqual(self.ctx.mock_calls, [])

    def test_invalidated_mapping_restores_binding_and_rejects_checkpoint(self):
        self.ctx.glUnmapBuffer.return_value = False
        with self.assertRaisesRegex(ValueError, "checkpoint invalidated"):
            _checkpoint(self.ctx, {2: STORAGE, 7: FEEDBACK}, 9)
        self.ctx.glUnmapBuffer.assert_called_once_with(COPY_READ)
        self.assertEqual(self.ctx.glBindBuffer.call_args_list,
                         [call(COPY_READ, 102), call(COPY_READ, 109)])

    def test_failed_mapping_restores_binding_without_unmapping(self):
        self.ctx.glMapBufferRange.side_effect = (None,)
        with self.assertRaisesRegex(ValueError, "checkpoint mapping failed"):
            _checkpoint(self.ctx, {2: STORAGE}, 5)
        self.ctx.glUnmapBuffer.assert_not_called()
        self.assertEqual(self.ctx.glBindBuffer.call_args_list,
                         [call(COPY_READ, 102), call(COPY_READ, 109)])


@patch("gles_play.Context", Pixel)
class GLESFrameIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name, "source.pvrcbn")
        self.dst = Path(tmp.name, "trim.pvrcbn")

    def capture(self, second=SECOND, switch=10, attachment=14):
        # Primary UIDs 0–9 release the context. Worker UIDs 10–18 render
        # both frames and release it again. Primary UIDs 19–21 destroy it.
        primary = SETUP + STRING + RELEASE + pack("II", 1, 19) + DESTROY
        worker = (pack("II", 1, switch) + BIND + DRAW + FIRST + SWAP
                  + STRING + second + READ + EXTERNAL + SWAP + RELEASE)
        header = metadata()[:12] + field(2, field(1, pack("Q", 42)))
        with ZipFile(self.src, "w") as archive:
            archive.writestr("0.calls.pvrcbn.part", metadata() + block(primary))
            archive.writestr("1.calls.pvrcbn.part", header + block(worker))
            archive.writestr("0.data.pvrcbn.part",
                             full_stream._DATA_HEADER + pack("QI", 1, 8) + block(b"A1\0"))
            archive.writestr("1.data.pvrcbn.part",
                             full_stream._DATA_HEADER + pack("QI", 42, attachment)
                             + block(b"Test\0") + bytes(3) + pack("I", 16) + block(b"rgba"))

    def test_switch_back_and_renumber_external_data_for_repeated_selections(self):
        self.capture()
        index = FrameIndex(self.src)
        index.run()
        result = index.select(self.dst, 1, 1)
        self.assertTrue(result["exact_source_frames"])
        self.assertEqual(result["prefix_draws"], 0)
        regions = result["regions"]
        self.assertEqual(regions["source_roi"], dict(first_uid=14, last_uid=17, record_count=4))
        self.assertEqual(regions["roi"], dict(first_uid=11, last_uid=14, record_count=4))
        self.assertEqual(regions["frame_roi"], regions["roi"])
        self.assertEqual(regions["shader_roi"], dict(
            first_uid=12, last_uid=12, first_record="glDispatchCompute",
            last_record="glDispatchCompute", record_count=1,
            recorded_draws=0, recorded_dispatches=1))
        self.assertEqual(regions["teardown"], dict(first_uid=15, last_uid=18, record_count=4))
        threads, data = full_stream._read(self.dst)
        # A compact prefix omits the first draw, dispatch and swap. The
        # host read remains in the selected frame with an empty result.
        prefix = SETUP + STRING + RELEASE + BIND
        self.assertEqual(threads, [prefix + STRING + SECOND + READ + bytes(8) + SWAP + RELEASE + DESTROY])
        self.assertEqual(data, {8: block(b"A1\0"), 11: block(b"Test\0")})

        first = self.dst.with_name("first.pvrcbn")
        index.select(first, 0, 0)
        threads, data = full_stream._read(first)
        self.assertEqual(threads, [prefix + DRAW + FIRST + SWAP + RELEASE + DESTROY])
        self.assertEqual(data, {8: block(b"A1\0")})

    def test_dependent_frame_retries_with_prefix_work_and_new_attachment_uid(self):
        self.capture(second=DRAW)
        result = trim(self.src, self.dst, 1, 1)
        self.assertTrue(result["exact_source_frames"])
        self.assertEqual(result["prefix_draws"], 1)
        self.assertEqual(result["regions"]["roi"], dict(first_uid=13, last_uid=16, record_count=4))
        self.assertEqual(result["regions"]["shader_roi"]["first_uid"], 14)
        self.assertEqual(result["regions"]["shader_roi"]["last_uid"], 14)
        threads, data = full_stream._read(self.dst)
        self.assertIn(DRAW + FIRST + STRING + DRAW, threads[0])
        self.assertEqual(data, {8: block(b"A1\0"), 13: block(b"Test\0")})

    def test_mismatched_global_uids_never_publish(self):
        for options, reason in (({"switch": 11}, "thread switch UID"),
                                ({"attachment": 15}, "attachment mismatch")):
            with self.subTest(options=options):
                self.capture(**options)
                with self.assertRaisesRegex(ValueError, reason):
                    trim(self.src, self.dst, 1, 1)
                self.assertFalse(self.dst.exists())

    def test_correct_attachment_uid_on_wrong_thread_is_rejected(self):
        self.capture()
        index = FrameIndex(self.src)
        index.s.external_threads[14] = 0
        with self.assertRaisesRegex(ValueError, "attachment thread at UID 14"):
            index.run()
