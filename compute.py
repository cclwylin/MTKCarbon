"""Replay Sascha Willems' computeheadless GLSL example on trusted captures.

Accept either the 0.17 Vulkan example's recorded sequence or compute_writer's
normalized one-buffer stream. A digest pins the shader ABI to upstream
SaschaWillems/Vulkan 4415c09b08f3042d12c018944cc6641e1cca07d3.
"""
from hashlib import sha256
from pathlib import Path
import struct
import subprocess

from compute_writer import SHADER_SHA256
from reader import blocks

_PTR = object()  # Non-null recorded pointer. Never dereferenced.
_WHOLE = (1 << 64) - 1
_IGNORED = (1 << 32) - 1


class _Stream:
    def __init__(self, data):
        self.data = data
        self.pos = 0
        self.op = 0

    def require(self, condition, message):
        if not condition:
            raise ValueError(f'unsupported computeheadless trace at byte {self.pos} '
                             f'(opcode {self.op:#x}): {message}')

    def take(self, n):
        self.require(n <= len(self.data) - self.pos, 'truncated record')
        self.pos += n
        return self.data[self.pos - n:self.pos]

    def fields(self, fmt, *expected):
        """Match packed little-endian fields. None accepts any scalar."""
        layout = struct.Struct('<' + fmt)
        values = layout.unpack(self.take(layout.size))
        for value, wanted in zip(values, expected, strict=True):
            if wanted is _PTR:
                self.require(value != 0, 'null pointer or handle')
            elif wanted is not None:
                self.require(value == wanted, f'expected {wanted!r}, got {value!r}')
        return values

    def call(self, op, fmt='', *expected):
        self.op = op
        self.fields('I', op | 0x04000000)
        return self.fields(fmt, *expected)

    def output(self):
        # Null allocation callbacks, output pointer, VK_SUCCESS, new handle.
        return self.fields('QQIQ', 0, _PTR, 0, _PTR)[-1]

    def extensions(self):
        count = self.fields('IQ', 104, None)[1]
        self.take(count * 268)  # length + 256-byte name + specVersion


def _setup(s):
    # Carbon records the loader, layer and per-device capabilities inline.
    s.call(0x20007, 'II', 126, None)
    s.extensions()
    layers = s.fields('IQ', 121, None)[1]
    s.require(1 <= layers <= 2, 'expected recorder and optional observer')
    for _ in range(layers):
        s.fields('I', 101)
        s.take(536)  # VkLayerProperties with two length-prefixed names
        # The observer layer advertises no instance extensions.
        if s.data[s.pos:s.pos + 4] == struct.pack('<I', 104):
            s.extensions()
        s.fields('I', 0)
    s.fields('I', 0)
    s.call(0, 'QIQIIQIQ', _PTR, 1, _PTR, 47, 0, _PTR, 0, 0)
    for _ in range(2):  # Application and engine names, each padded to 4 bytes
        n = s.fields('QQ', _PTR, None)[1]
        s.take((n + 3) & ~3)
        s.fields('I', None)
    s.fields('IIQIQ', 1 << 22, 0, 0, 0, 0)
    instance = s.output()

    phys = s.call(0x20000, 'QQQ', instance, 1, _PTR)[2]
    s.extensions()
    for tag, stype, length in ((122, 1000059001, 868), (123, 1000059006, 472),
                                (125, 1000059000, 220)):
        s.fields('IIQ', tag, stype, 0)
        s.take(length)
    s.fields('IQIQ', 124, 1, 1000059005, 0)
    s.take(24)
    s.fields('I', 0)
    s.call(2, 'QQQII', instance, _PTR, 0, 0, 1)
    s.call(2, 'QQQIIQQ', instance, _PTR, _PTR, 0, 1, 1, phys)
    s.call(5, 'QQ', phys, _PTR)
    s.take(868)
    s.call(6, 'QQQI', phys, _PTR, 0, 1)
    s.call(6, 'QQQIQ', phys, _PTR, _PTR, 1, 1)
    s.take(24)
    count = s.call(16, 'QQQQII', phys, 0, _PTR, 0, 0, None)[-1]
    s.call(16, 'QQQQIIQ', phys, 0, _PTR, _PTR, 0, count, count)
    s.take(count * 268)

    s.call(11, 'QQIQIIIQQ', phys, _PTR, 3, _PTR, 48, 0, 1, _PTR, 1)
    s.fields('IQIIIQQI', 2, 0, 0, 0, 1, _PTR, 1, None)
    s.fields('IQIQQ', 0, 0, 0, 0, 0)
    device = s.output()
    queue = s.call(17, 'QIIQQ', device, 0, 0, _PTR, _PTR)[-1]
    s.call(85, 'QQIQII', device, _PTR, 39, 0, 2, 0)
    return instance, phys, device, queue, s.output()


def _buffer(s, device, phys, usage):
    size = s.call(0x20000032, 'QQIQIQIIIQ', device, _PTR, 12, 0, 0, None,
                  usage, 0, 0, 0)[5]
    s.require(0 < size <= 16384 and size % 4 == 0, 'invalid uint32 buffer size')
    handle = s.output()
    s.fields('Q', 0)
    s.call(0x20002, 'QQIIQQQII', device, handle, 127, 1000146003, 0, size, None, None, 0)
    s.call(7, 'QQ', phys, _PTR)
    s.take(472)
    s.call(28, 'QQQQQI', device, handle, _PTR, size, None, None)
    s.call(0x20000015, 'QQIQQI', device, _PTR, 5, 0, size, None)
    memory = s.output()
    s.fields('Q', 0)
    return handle, memory, size


def _mapped_range(s, device, memory, op):
    s.call(23, 'QQQQIQIQ', device, memory, 0, _WHOLE, 0, _PTR, 0, _PTR)
    s.call(op, 'QIQQIQQQQI', device, 1, _PTR, 1, 6, 0, memory, 0, _WHOLE, 0)
    s.call(24, 'QQ', device, memory)


def _pipeline(s, device, storage, *, normalized=False):
    s.call(74, 'QQIQIIIQQII', device, _PTR, 33, 0, 0, 1, 1, _PTR, 1, 7, 1)
    pool = s.output()
    s.call(72, 'QQIQIIQQIIIIQ', device, _PTR, 32, 0, 0, 1, _PTR, 1, 0, 7, 1, 32, 0)
    desc_layout = s.output()
    s.call(68, 'QQIQIIQQQIQ', device, _PTR, 30, 0, 0, 1, _PTR, 1, desc_layout, 0, 0)
    layout = s.output()
    s.call(77, 'QQIQQIQQQ', device, _PTR, 34, 0, pool, 1, _PTR, 1, desc_layout)
    desc = s.fields('QIQQ', _PTR, 0, 1, _PTR)[-1]
    s.call(79, 'QIQQIQQIIIIQ', device, 1, _PTR, 1, 35, 0, desc, 0, 0, 1, 7, 0)
    s.fields('QQQQQQIQ', _PTR, 1, storage, 0, 128 if normalized else _WHOLE, 0, 0, 0)
    cache = 0
    if not normalized:
        s.call(61, 'QQIQIQQ', device, _PTR, 17, 0, 0, 0, 0)
        cache = s.output()
    code_size, words = s.call(59, 'QQIQIQQQ', device, _PTR, 16, 0, 0, None, _PTR, None)[5::2]
    s.require(code_size == 4 * words <= 65536, 'invalid SPIR-V length')
    code = s.take(code_size)
    s.require(sha256(code).hexdigest() == SHADER_SHA256, 'unsupported SPIR-V module')
    module = s.output()
    s.call(66, 'QQIQQIQIIQIIQQQ4s', device, cache, 1, _PTR, 1, 29, 0, 0,
           18, 0, 0, 32, module, _PTR, 4, b'main')
    # One 32-bit specialization constant with ID 0.
    limit = s.fields('QIQQIIQQQQI', _PTR, 1, _PTR, 1, 0, 0, 4, 4, _PTR, 4, None)[-1]
    pipeline = s.fields('QQIQQIQQ', layout, 0, 0, 0, _PTR, 0, 1, _PTR)[-1]
    return code, limit, pool, desc_layout, layout, desc, cache, module, pipeline


def _submit(s, queue, cmd, fence, device):
    s.call(18, 'QIQQIQIQ', queue, 1, _PTR, 1, 4, 0, 0, 0)
    if s.fields('Q', None)[0]:  # Optional pointer to an empty wait stage array
        s.fields('Q', 0)
    s.fields('IQQQIQQI', 1, _PTR, 1, cmd, 0, 0, fence, 0)
    if fence:
        s.call(39, 'QIQQQIQI', device, 1, _PTR, 1, fence, 1, _WHOLE, 0)


def _barrier(s, cmd, handle, src, dst, read, write):
    s.call(126, 'QIIIIQIQQIQ', cmd, src, dst, 0, 0, 0, 1, _PTR, 1, 44, 0)
    s.fields('IIIIQQQIQ', read, write, _IGNORED, _IGNORED, handle, 0, _WHOLE, 0, 0)


def _dispatch(s, cmd, pipeline, layout, desc):
    s.call(93, 'QIQ', cmd, 1, pipeline)
    s.call(103, 'QIQIIQQQIQ', cmd, 1, layout, 0, 1, _PTR, 1, desc, 0, 0)
    return s.call(110, 'QIII', cmd, None, 1, 1)[1:]


def _normalized(s):
    """The local encoder uses a fixed device prefix and vkCmdUpdateBuffer."""
    from compute_writer import STORAGE, MEMORY
    from writer import DEVICE, INSTANCE, POOL, QUEUE, buffer, setup
    prefix = setup() + buffer(STORAGE, 128, usage=0x23)
    s.require(s.take(len(prefix)) == prefix, 'unrecognized MTKCarbon setup')
    code, limit, dp, dl, layout, desc, _, module, pipeline = _pipeline(
        s, DEVICE, STORAGE, normalized=True)
    cmd = s.call(88, 'QQIQQIIQIQQ', DEVICE, _PTR, 40, 0, POOL, 0, 1, _PTR, 0, 1, _PTR)[-1]
    s.call(90, 'QQIQIQI', cmd, _PTR, 42, 0, 0, 0, 0)
    s.call(117, 'QQQQQQ', cmd, STORAGE, 0, 128, _PTR, 128)
    data = s.take(128)
    s.call(126, 'QIIIIQQIQIIIQIQ', cmd, 0x1000, 0x800, 0, 1, _PTR, 1,
           46, 0, 0x1000, 0x60, 0, 0, 0, 0)
    groups = _dispatch(s, cmd, pipeline, layout, desc)
    s.require(limit == groups[0] == 32, 'expected 32-element dispatch')
    s.call(126, 'QIIIIQQIQIIIQIQ', cmd, 0x800, 0x4000, 0, 1, _PTR, 1,
           46, 0, 0x40, 0x2000, 0, 0, 0, 0)
    s.call(91, 'QI', cmd, 0)
    _submit(s, QUEUE, cmd, 0, DEVICE)
    s.call(19, 'QI', QUEUE, 0)
    s.call(23, 'QQQQIQIQ', DEVICE, MEMORY, 0, 128, 0, _PTR, 0, _PTR)
    s.call(24, 'QQ', DEVICE, MEMORY)
    for op, handle in ((86, POOL), (67, pipeline), (60, module), (75, dp), (69, layout),
                       (73, dl), (51, STORAGE), (22, MEMORY)):
        s.call(op, 'QQQ', DEVICE, handle, 0)
    s.call(12, 'QQ', DEVICE, 0)
    s.call(1, 'QQ', INSTANCE, 0)
    return code, data, limit, groups


def _original(s):
    instance, phys, device, queue, pool = _setup(s)
    host, hm, size = _buffer(s, device, phys, 3)
    ptr = s.call(23, 'QQQQIQIQ', device, hm, 0, size, 0, _PTR, 0, _PTR)[-1]
    s.call(0x20003, 'QQQ', ptr, 0, size)  # Carbon's mapped-memory data record
    data = s.take(size)
    s.call(24, 'QQ', device, hm)
    s.call(29, 'QQQQI', device, host, hm, 0, 0)
    _mapped_range(s, device, hm, 25)
    storage, sm, n = _buffer(s, device, phys, 35)
    s.require(n == size and storage != host and sm != hm, 'incompatible staging buffer')
    s.call(29, 'QQQQI', device, storage, sm, 0, 0)

    def allocate():
        return s.call(88, 'QQIQQIIQIQQ', device, _PTR, 40, 0, pool, 0, 1, _PTR, 0, 1, _PTR)[-1]

    first = allocate()
    s.call(90, 'QQIQIQI', first, _PTR, 42, 0, 0, 0, 0)
    s.call(112, 'QQQIQQQQQ', first, host, storage, 1, _PTR, 1, 0, 0, size)
    s.call(91, 'QI', first, 0)
    s.call(35, 'QQIQI', device, _PTR, 8, 0, 0)
    fence = s.output()
    _submit(s, queue, first, fence, device)
    s.call(36, 'QQQ', device, fence, 0)
    s.call(89, 'QQIQQQ', device, pool, 1, _PTR, 1, first)

    code, limit, dp, dl, layout, desc, cache, module, pipeline = _pipeline(s, device, storage)
    cmd = allocate()
    s.call(35, 'QQIQI', device, _PTR, 8, 0, 1)
    fence = s.output()
    s.call(90, 'QQIQIQI', cmd, _PTR, 42, 0, 0, 0, 0)
    _barrier(s, cmd, storage, 0x4000, 0x800, 0x4000, 0x20)
    groups = _dispatch(s, cmd, pipeline, layout, desc)
    _barrier(s, cmd, storage, 0x800, 0x1000, 0x40, 0x800)
    s.call(112, 'QQQIQQQQQ', cmd, storage, host, 1, _PTR, 1, 0, 0, size)
    _barrier(s, cmd, host, 0x1000, 0x4000, 0x1000, 0x2000)
    s.call(91, 'QI', cmd, 0)
    s.call(37, 'QIQQQI', device, 1, _PTR, 1, fence, 0)
    _submit(s, queue, cmd, fence, device)
    _mapped_range(s, device, hm, 26)
    s.call(19, 'QI', queue, 0)
    for op, handle in ((51, storage), (22, sm), (51, host), (22, hm), (69, layout),
                       (73, dl), (75, dp), (67, pipeline), (62, cache), (36, fence),
                       (86, pool), (60, module)):
        s.call(op, 'QQQ', device, handle, 0)
    s.call(12, 'QQ', device, 0)
    s.call(1, 'QQ', instance, 0)
    return code, data, limit, groups


def _decode(part):
    meta, spans = blocks(part)
    if len(spans) != 1:
        raise ValueError('computeheadless requires a single calls block')
    start, end = spans[0]
    s = _Stream(memoryview(part)[start:end])
    decode = _normalized if meta['build'] == 'MTKCarbon' else _original
    code, data, limit, groups = decode(s)
    s.require(s.pos == len(s.data), 'unexpected trailing commands')
    size = len(data)
    s.require(0 < limit <= size // 4 and 0 < groups[0] <= 4096, 'invalid dispatch bounds')
    s.require(max(struct.unpack(f'<{size // 4}I', data)) <= 65536, 'excessive loop bound')
    return struct.pack('<6I', len(code), size, limit, *groups) + code + data, size


def run(part: bytes) -> bytes:
    """Execute the supported dispatch and return the recorded staging range."""
    payload, size = _decode(part)
    executable = Path(__file__).resolve().parent / 'native' / 'mtk-compute'
    try:
        result = subprocess.run([executable], input=payload, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'cannot run Vulkan compute player: {exc}') from exc
    if result.returncode or len(result.stdout) != size:
        raise ValueError(f'Vulkan compute failed: {result.stderr.decode(errors="replace").strip()}')
    return result.stdout
