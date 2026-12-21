"""Independent playback of Sascha Willems' renderheadless on lavapipe.

New MTK captures replay their staging copies and linear-image readback.
For vendor and legacy captures, decode the three push constants, indexed
draws, staged data and shaders for the dedicated RGBA8 buffer worker.
"""
from hashlib import sha256
from math import isfinite
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from compute import _PTR, _Stream, _setup, _submit
from reader import blocks, u32
from render_writer import SHADERS, encode

_EXTENT = (1024, 1024)
_FRAME_BYTES = 1024 * 1024 * 4
_MODULE_SIZES = (1028, 500)


class _RenderStream(_Stream):
    def require(self, condition, message):
        if not condition:
            raise ValueError(f'unsupported renderheadless trace at byte {self.pos} '
                             f'(opcode {self.op:#x}): {message}')

    def initialize(self):
        self.instance, self.physical, self.device, self.queue, self.pool = _setup(self)

    def allocate_command(self):
        return self.call(88, 'QQIQQIIQIQQ', self.device, _PTR, 40, 0, self.pool, 0,
                         1, _PTR, 0, 1, _PTR)[-1]

    def submit(self, cmd):
        self.call(91, 'QI', cmd, 0)
        self.call(35, 'QQIQI', self.device, _PTR, 8, 0, 0)
        fence = self.output()
        _submit(self, self.queue, cmd, fence, self.device)
        self.call(36, 'QQQ', self.device, fence, 0)

    def memory(self, resource, size, image=False):
        # Carbon's internal requirements record, then the application's
        # requirements query, memory type enumeration and allocation.
        self.call(0x20001 if image else 0x20002, 'QQIIQQQII', self.device,
                  resource, 127, 1000146003, 0, size, None, None, 0)
        self.call(30 if image else 28, 'QQQQQI', self.device, resource, _PTR,
                  size, None, None)
        self.call(7, 'QQ', self.physical, _PTR)
        self.take(472)
        self.call(0x20000015, 'QQIQQI', self.device, _PTR, 5, 0, size, None)
        mem = self.output()
        self.fields('Q', 0)
        return mem

    def buffer(self, size, usage):
        self.call(0x20000032, 'QQIQIQIIIQ', self.device, _PTR, 12, 0, 0, size,
                  usage, 0, 0, 0)
        buf = self.output()
        self.fields('Q', 0)
        return buf, self.memory(buf, size)

    def upload(self, cmd, size, usage):
        src, mem = self.buffer(size, 1)
        ptr = self.call(23, 'QQQQIQIQ', self.device, mem, 0, size, 0, _PTR, 0, _PTR)[-1]
        self.call(0x20003, 'QQQ', ptr, 0, size)
        data = self.take(size)
        self.call(24, 'QQ', self.device, mem)
        self.call(29, 'QQQQI', self.device, src, mem, 0, 0)
        dst, allocation = self.buffer(size, usage | 2)
        self.require(dst != src and allocation != mem, 'aliased staging buffer')
        self.call(29, 'QQQQI', self.device, dst, allocation, 0, 0)
        self.call(90, 'QQIQIQI', cmd, _PTR, 42, 0, 0, 0, 0)
        self.call(112, 'QQQI5Q', cmd, src, dst, 1, _PTR, 1, 0, 0, size)
        self.submit(cmd)
        self.call(51, 'QQQ', self.device, src, 0)
        self.call(22, 'QQQ', self.device, mem, 0)
        return dst, allocation, data

    def image(self, fmt, usage, aspect):
        # No aspect requests a linear transfer destination without an image view.
        self.call(54, 'QQIQI', self.device, _PTR, 14, 0, 0)
        self.fields('12IQI', 1, fmt, *_EXTENT, 1, 1, 1, 1, int(not aspect), usage, 0, 0, 0, 0)
        image = self.output()
        mem = self.memory(image, _FRAME_BYTES * (2 if fmt == 130 else 1), image=True)
        self.call(31, 'QQQQI', self.device, image, mem, 0, 0)
        if not aspect:
            return image, mem, None
        self.call(57, 'QQIQIQ11I', self.device, _PTR, 15, 0, 0, image, 1, fmt,
                  0, 0, 0, 0, aspect, 0, 1, 0, 1)
        return image, mem, self.output()


def _target(s, color_view, depth_view):
    # VkRenderPass with RGBA8 and D32_SFLOAT_S8_UINT. The color attachment
    # becomes TRANSFER_SRC_OPTIMAL for the later vkCmdCopyImage.
    s.call(82, 'QQIQIIQQ', s.device, _PTR, 38, 0, 0, 2, _PTR, 2)
    s.fields('9I', 0, 37, 1, 1, 0, 2, 1, 0, 6)
    s.fields('9I', 0, 130, 1, 1, 1, 2, 1, 0, 3)
    s.fields('IQQIIIQ', 1, _PTR, 1, 0, 0, 0, 0)
    s.fields('IQQIIQQIIIQ', 1, _PTR, 1, 0, 2, 0, _PTR, 1, 3, 0, 0)
    s.fields('IQQ', 2, _PTR, 2)
    s.fields('7I', 0xffffffff, 0, 8192, 1024, 32768, 384, 1)
    s.fields('7I', 0, 0xffffffff, 1024, 8192, 384, 32768, 1)
    render_pass = s.output()
    s.call(80, 'QQIQIQI4QIII', s.device, _PTR, 37, 0, 0, render_pass, 2,
           _PTR, 2, color_view, depth_view, *_EXTENT, 1)
    return render_pass, s.output()


def _pipeline(s, render_pass):
    s.call(72, 'QQIQIIQ', s.device, _PTR, 32, 0, 0, 0, 0)
    descriptor = s.output()
    s.call(68, 'QQIQIIQIQQIII', s.device, _PTR, 30, 0, 0, 0, 0, 1, _PTR, 1, 1, 0, 64)
    layout = s.output()
    s.call(61, 'QQIQIQQ', s.device, _PTR, 17, 0, 0, 0, 0)
    cache = s.output()
    shaders, modules = [], []
    for size in _MODULE_SIZES:
        s.call(59, 'QQIQIQQQ', s.device, _PTR, 16, 0, 0, size, _PTR, size // 4)
        shaders.append(s.take(size))
        modules.append(s.output())

    s.call(65, 'QQIQQIQIIQQ', s.device, cache, 1, _PTR, 1, 28, 0, 0, 2, _PTR, 2)
    for stage, module in zip((1, 16), modules):
        s.fields('IQIIQQQ4sQ', 18, 0, 0, stage, module, _PTR, 4, b'main', 0)

    def state(stype, fmt, *values):
        s.fields('QIQI', _PTR, stype, 0, 0)
        s.fields(fmt, *values)

    state(19, 'IQQ3I', 1, _PTR, 1, 0, 24, 0)
    s.fields('IQQ8I', 2, _PTR, 2, 0, 0, 106, 0, 1, 0, 106, 12)
    state(20, 'IIQ', 3, 0, 0)
    state(22, 'IQIQ', 1, 0, 1, 0)
    state(23, '6I4f', 0, 0, 0, 2, 1, 0, 0., 0., 0., 1.)  # Cull back, clockwise
    state(24, 'IIfQII', 1, 0, 0., 0, 0, 0)
    state(25, '5I', 1, 1, 3, 0, 0)  # Depth test/write, less or equal
    s.take(64)  # Stencil and depth bounds disabled
    state(26, 'IIIQQ', 0, 0, 1, _PTR, 1)
    s.fields('8I', 0, 0, 0, 0, 0, 0, 0, 15)
    s.fields('Q4f', 4, 0., 0., 0., 0.)
    state(27, 'IQQII', 2, _PTR, 2, 0, 1)
    s.fields('QQIQi', layout, render_pass, 0, 0, -1)
    pipeline = s.fields('QQIQQ', 0, _PTR, 0, 1, _PTR)[-1]
    return descriptor, layout, cache, modules, shaders, pipeline


def _draw(s, render_pass, fb, pipeline, layout, vertex, index):
    cmd = s.allocate_command()
    s.call(90, 'QQIQIQI', cmd, _PTR, 42, 0, 0, 0, 0)
    s.call(133, 'QQIQQQ5IQQ', cmd, _PTR, 43, 0, render_pass, fb, 0, 0, *_EXTENT, 2, _PTR, 2)
    clear = s.fields('4f', None, None, None, None)
    s.fields('f4I', 1., 0, None, None, 0)
    s.call(94, 'QIIQQ6f', cmd, 0, 1, _PTR, 1, 0., 0., *_EXTENT, 0., 1.)
    s.call(95, 'QIIQQ4I', cmd, 0, 1, _PTR, 1, 0, 0, *_EXTENT)
    s.call(93, 'QIQ', cmd, 0, pipeline)
    s.call(105, 'QII6Q', cmd, 0, 1, _PTR, 1, vertex, _PTR, 1, 0)
    s.call(104, 'QQQI', cmd, index, 0, 1)
    matrices, counts = [], []
    for _ in range(3):
        s.call(132, 'QQ3IQQ', cmd, layout, 1, 0, 64, _PTR, 64)
        matrices.append(s.take(64))
        counts.append(s.call(107, 'Q5I', cmd, None, 1, 0, 0, 0)[1])
    s.call(135, 'Q', cmd)
    s.submit(cmd)
    s.call(20, 'QI', s.device, 0)
    return clear, counts, b''.join(matrices)


def _readback(s, color):
    dest, mem, _ = s.image(37, 2, 0)
    cmd = s.allocate_command()

    def barrier(src, dst, old, new):
        s.call(126, 'Q4IQIQIQQ', cmd, 4096, 4096, 0, 0, 0, 0, 0, 1, _PTR, 1)
        s.fields('IQ6IQ5I', 45, 0, src, dst, old, new, 0xffffffff, 0xffffffff,
                 dest, 1, 0, 1, 0, 1)

    s.call(90, 'QQIQIQI', cmd, _PTR, 42, 0, 0, 0, 0)
    barrier(0, 4096, 0, 7)
    s.call(113, 'QQIQIIQQ', cmd, color, 6, dest, 7, 1, _PTR, 1)
    s.fields('17I', *(1, 0, 0, 1, 0, 0, 0) * 2, *_EXTENT, 1)
    barrier(4096, 32768, 7, 1)
    s.submit(cmd)
    s.call(56, 'QQQ3I6Q', s.device, dest, _PTR, 1, 0, 0, _PTR,
           0, _FRAME_BYTES, 4096, _FRAME_BYTES, 0)
    s.call(23, 'QQQQIQIQ', s.device, mem, 0, (1 << 64) - 1, 0, _PTR, 0, _PTR)
    s.call(24, 'QQ', s.device, mem)
    s.call(22, 'QQQ', s.device, mem, 0)
    s.call(55, 'QQQ', s.device, dest, 0)
    s.call(19, 'QI', s.queue, 0)


def _original(code):
    s = _RenderStream(code)
    s.initialize()
    cmd = s.allocate_command()
    vertex, vm, vertices = s.upload(cmd, 72, 0x80)
    index, im, indices = s.upload(cmd, 12, 0x40)
    s.require(vertex != index and vm != im, 'aliased draw buffers')
    s.call(9, 'QIQIII', s.physical, 130, _PTR, None, None, None)
    color, cm, cv = s.image(37, 0x11, 1)
    depth, dm, dv = s.image(130, 0x20, 6)
    render_pass, fb = _target(s, cv, dv)
    descriptor, layout, cache, modules, shaders, pipeline = _pipeline(s, render_pass)
    clear, counts, matrices = _draw(s, render_pass, fb, pipeline, layout, vertex, index)
    _readback(s, color)
    for op, handle in ((51, vertex), (22, vm), (51, index), (22, im),
                       (58, cv), (55, color), (22, cm), (58, dv), (55, depth), (22, dm),
                       (83, render_pass), (81, fb), (69, layout), (73, descriptor),
                       (67, pipeline), (62, cache), (86, s.pool), (60, modules[0]), (60, modules[1])):
        s.call(op, 'QQQ', s.device, handle, 0)
    s.call(12, 'QQ', s.device, 0)
    s.call(1, 'QQ', s.instance, 0)
    s.require(s.pos == len(code), 'trailing calls')
    return _payload(clear, counts, vertices, indices, matrices, shaders)


def _payload(clear, counts, vertices, indices, matrices, shaders):
    if tuple(sha256(module).hexdigest() for module in shaders) != SHADERS:
        raise ValueError('unexpected renderheadless shader')
    if any(c not in (0, 3) for c in counts) or max(struct.unpack('<3I', indices)) > 2:
        raise ValueError('invalid renderheadless draw')
    if not all(map(isfinite, (*clear, *struct.unpack('<18f', vertices), *struct.unpack('<48f', matrices)))):
        raise ValueError('non-finite renderheadless input')
    return (struct.pack('<II4f3I2I', *_EXTENT, *clear, *counts, *_MODULE_SIZES) +
            vertices + indices + matrices + b''.join(shaders))


def _normalized(code):
    # MTK uses inline updates instead of the original staging copies.
    # Walk to each operand by record type and size. decode() checks every
    # remaining byte, including the transfer and cleanup, by re-encoding.
    s = _RenderStream(code)

    def skip(*records):
        for op, size in records:
            s.call(op)
            s.take(size - 4)

    skip((0, 88), (0x20000, 1700), (2, 52), (11, 160), (17, 36), (85, 68))
    for _ in range(3):
        skip((0x20000032, 100), (0x20002, 60), (0x20000015, 80), (29, 40))
    for _ in range(2):
        skip((54, 124), (0x20001, 60), (0x20000015, 80), (31, 40), (57, 116))
    skip((82, 308), (80, 120), (68, 108))

    shaders = []
    for size in _MODULE_SIZES:
        s.call(59, 'QQIQIQQQ', _PTR, _PTR, 16, 0, 0, size, _PTR, size // 4)
        shaders.append(s.take(size))
        s.output()
    skip((65, 836), (60, 28), (60, 28), (88, 76), (90, 48))
    uploads = []
    for size in (72, 12):
        s.call(117, '6Q', _PTR, _PTR, 0, size, _PTR, size)
        uploads.append(s.take(size))
    skip((126, 88))
    s.call(133, 'QQIQQQ5IQQ', _PTR, _PTR, 43, 0, _PTR, _PTR, 0, 0, *_EXTENT, 2, _PTR, 2)
    clear = s.fields('4f', None, None, None, None)
    s.take(20)
    skip((94, 60), (95, 52), (93, 24), (105, 68), (104, 32))
    matrices, counts = [], []
    for _ in range(3):
        s.call(132, 'QQ3IQQ', _PTR, _PTR, 1, 0, 64, _PTR, 64)
        matrices.append(s.take(64))
        counts.append(s.call(107, 'Q5I', _PTR, None, 1, 0, 0, 0)[1])
    return _payload(clear, counts, *uploads, b''.join(matrices), shaders)


def decode(part: bytes) -> bytes:
    if len(part) > 1 << 20:
        raise ValueError('renderheadless part too large')
    meta, spans = blocks(part)
    code = b''.join(part[start:end] for start, end in spans)
    if meta['build'] != 'MTKCarbon':
        return _original(code)
    payload = _normalized(code)
    if encode(payload) != part:
        raise ValueError('unsupported normalized renderheadless state')
    return payload


def _run_full(part):
    """Replay the staging copies and read back the actual linear image."""
    import full_stream

    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        trace = work / "0.calls.pvrcbn.part"
        trace.write_bytes(part)
        calls, data = full_stream.prepare(trace, work)
        output = work / "image.rgba"
        env = dict(os.environ, VK_LAYER_PATH=str(root / "tests/headless_observer"),
                   VK_INSTANCE_LAYERS="VK_LAYER_MTK_render_check", MTK_RENDER_RAW=str(output))
        try:
            subprocess.run([root / "native/mtk-full", calls, data, "--offscreen"],
                           env=env, check=True, timeout=30)
        except subprocess.TimeoutExpired as error:
            raise ValueError("renderheadless playback timed out") from error
        if not output.is_file() or output.stat().st_size != _FRAME_BYTES:
            raise ValueError("expected one 1024x1024 RGBA8 readback")
        return (*_EXTENT, output.read_bytes())


def has_linear_readback(part: bytes) -> bool:
    """The newer MTK recorder stores a complete offscreen Vulkan command stream."""
    if len(part) > 1 << 20:
        raise ValueError('renderheadless part too large')
    meta, spans = blocks(part)
    return meta['build'] == 'MTKCarbon' and u32(part, spans[0][0]) == 0x04020007


def run(part: bytes) -> tuple[int, int, bytes]:
    """Draw the recorded geometry on Vulkan and return the raw RGBA8 result."""
    if has_linear_readback(part):
        return _run_full(part)
    payload = decode(part)
    worker = Path(__file__).resolve().parent / 'native' / 'mtk-renderheadless'
    try:
        proc = subprocess.run([worker], input=payload, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'cannot run Vulkan renderheadless worker: {error}') from error
    if proc.returncode or len(proc.stdout) != _FRAME_BYTES:
        raise ValueError(f'renderheadless failed: {proc.stderr.decode(errors="replace").strip()}')
    return (*_EXTENT, proc.stdout)
