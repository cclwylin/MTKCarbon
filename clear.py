"""Decode one headless vkmark clear frame and replay it on Vulkan.

Both the 0.17 lavapipe capture and the compact MTKCarbon writer profile use
the same swapchain, image transitions, clear and present commands. Walk the
stream in order so no draw, compute work or extra frame is silently dropped.
"""
import math
from pathlib import Path
import struct
import subprocess

from compute import _PTR, _Stream
from reader import blocks

_COLOR_RANGE = (1, 0, 1, 0, 1)  # color aspect, mip 0, array layer 0
_IGNORED = 0xffffffff
_TRANSFER = 4096
_TRANSFER_DST = 7
_PRESENT = 1000001002


class _ClearStream(_Stream):
    def require(self, condition, message):
        if not condition:
            raise ValueError(f'unsupported clear trace at byte {self.pos} '
                             f'(opcode {self.op:#x}): {message}')

    def names(self, count):
        self.fields('IQQ', count, _PTR, count)
        for _ in range(count):
            n = self.fields('QQ', _PTR, None)[1]
            self.take((n + 3) & ~3)

    def families(self, physical):
        self.call(6, 'QQQI', physical, _PTR, 0, 1)
        self.call(6, 'QQQIQ', physical, _PTR, _PTR, 1, 1)
        self.take(24)  # VkQueueFamilyProperties

    def barrier(self, cmd, image, src, dst, old, new, stage):
        self.call(126, 'Q4IQIQIQQ', cmd, _TRANSFER, stage, 0, 0, 0, 0, 0, 1, _PTR, 1)
        self.fields('IQ6IQ5I', 45, 0, src, dst, old, new,
                    _IGNORED, _IGNORED, image, *_COLOR_RANGE)


def _setup(s, original):
    # The original recording also contains loader, layer and surface queries.
    if original:
        s.call(0x20007, 'II', 126, None)
        s.extensions()
        s.fields('IQI', 121, 1, 101)
        s.take(536)
        s.extensions()
        s.fields('Q', 0)
        s.call(0, 'QIQIIQIQ', _PTR, 1, _PTR, 47, 0, _PTR, 0, 0)
        length = s.fields('QQ', _PTR, None)[1]
        s.take((length + 3) & ~3)
        s.fields('IQIIIQ', 0, 0, 0, 1 << 22, 0, 0)
    else:
        s.call(0, 'QIQIQIQ', _PTR, 1, 0, 0, 0, 0, 0)
    s.names(2)
    instance = s.output()
    physical = s.call(0x20000, 'QQQ', instance, 1, _PTR)[2]
    s.extensions()
    for tag, stype, size in ((122, 1000059001, 868), (123, 1000059006, 472),
                             (125, 1000059000, 220)):
        s.fields('IIQ', tag, stype, 0)
        s.take(size)
    s.fields('IQIQ', 124, 1, 1000059005, 0)
    s.take(24)
    s.fields('I', 0)
    if original:
        s.call(2, 'QQQII', instance, _PTR, 0, 0, 1)
    s.call(2, 'QQQIIQQ', instance, _PTR, _PTR, 0, 1, 1, physical)
    if original:
        for _ in range(4):
            s.families(physical)
        n = s.call(16, 'QQQQII', physical, 0, _PTR, 0, 0, None)[-1]
        s.call(16, 'QQQQIIQ', physical, 0, _PTR, _PTR, 0, n, n)
        s.take(n * 268)
        s.call(11, 'QQIQI', physical, _PTR, 3, _PTR, 48)
    else:
        s.call(11, 'QQIQ', physical, _PTR, 3, 0)
    s.fields('IIQQ', 0, 1, _PTR, 1)
    s.fields('IQIIIQQf', 2, 0, 0, 0, 1, _PTR, 1, 1.)
    s.fields('IQ', 0, 0)
    s.names(1)
    s.fields('Q', _PTR if original else 0)
    if original:
        s.take(220)  # VkPhysicalDeviceFeatures
    device = s.output()
    queue = s.call(17, 'QIIQQ', device, 0, 0, _PTR, _PTR)[-1]
    s.call(85, 'QQIQII', device, _PTR, 39, 0, 2 if original else 0, 0)
    pool = s.output()
    if original:
        s.families(physical)
        s.call(17, 'QIIQQ', device, 0, 0, _PTR, queue)
    s.call(351, 'QQIQI', instance, _PTR, 1000256000, 0, 0)
    surface = s.output()
    if original:
        s.call(150, 'QQQI', physical, surface, _PTR, 0)
        s.take(52)
        s.call(149, 'QIQQII', physical, 0, surface, _PTR, 0, 1)
        for op, stride in ((151, 8), (152, 4)):
            n = s.call(op, '4QII', physical, surface, _PTR, 0, 0, None)[-1]
            s.call(op, '4QIIQ', physical, surface, _PTR, _PTR, 0, n, n)
            s.take(n * stride)
    return instance, physical, device, queue, pool, surface


def _decode(part: bytes):
    _, spans = blocks(part)
    if len(spans) != 1:
        raise ValueError('clear player requires one calls block')
    start, end = spans[0]
    s = _ClearStream(memoryview(part)[start:end])
    original = s.data[:4] == struct.pack('<I', 0x04020007)
    instance, physical, device, queue, pool, surface = _setup(s, original)

    # vkCreateSwapchainKHR with one layer, RGBA8 UNORM, transfer destination.
    s.call(0x20000099, 'QQIQIQ', device, _PTR, 1000001000, 0, 0, surface)
    width, height = s.fields('9IQQI', 4, 37, 0, None, None, 1, 18, 0, 1, _PTR, 1, 0)[3:5]
    s.require(0 < width <= 4096 and 0 < height <= 4096, 'invalid extent')
    s.fields('4IQ', 1, 1, 1, 0, 0)
    swap = s.output()
    s.fields('I', 4)
    s.call(155, '4QII', device, swap, _PTR, 0, 0, 4)
    s.call(155, '4QIIQ', device, swap, _PTR, _PTR, 0, 4, 4)
    images = s.fields('4Q', *([_PTR] * 4))
    s.require(len(set(images)) == 4, 'duplicate swapchain image')

    def sync(op, flags):
        s.call(op, 'QQIQI', device, _PTR, 9 if op == 40 else 8, 0, flags)
        return s.output()

    waits, fences = [], []
    if original:
        for _ in images:
            waits.append(sync(40, 0))
            fences.append(sync(35, 1))
        s.call(5, 'QQ', physical, _PTR)
        s.take(868)
    else:
        waits.append(sync(40, 0))
        done = sync(40, 0)
    count = 4 if original else 1
    s.call(88, 'QQIQQIIQIQ', device, _PTR, 40, 0, pool, 0, count, _PTR, 0, count)
    cmds = s.fields(f'{count}Q', *([_PTR] * count))
    if original:
        done = sync(40, 0)
        s.call(39, 'QIQQQIQI', device, 1, _PTR, 1, fences[0], 1, None, 0)
        s.call(37, 'QIQQQI', device, 1, _PTR, 1, fences[0], 0)

    index = s.call(0x2000009c, '6QII', device, swap, None, waits[0],
                   fences[0] if original else 0, _PTR, 0, None)[-1]
    s.require(index < len(images), 'invalid acquired image')
    image = images[index]
    fence = sync(35, 0) if original else 0
    cmd = s.call(90, 'QQIQIQI', _PTR, _PTR, 42, 0, None, 0, 0)[0]
    s.require(cmd in cmds, 'unknown command buffer')
    s.barrier(cmd, image, 0, 4096, 0, _TRANSFER_DST, _TRANSFER)
    s.call(119, 'QQIQ', cmd, image, _TRANSFER_DST, _PTR)
    color = s.fields('4f', None, None, None, None)
    s.require(all(map(math.isfinite, color)), 'non-finite clear color')
    s.fields('IQQ5I', 1, _PTR, 1, *_COLOR_RANGE)
    s.barrier(cmd, image, 4096, 0, _TRANSFER_DST, _PRESENT, 8192)
    s.call(91, 'QI', cmd, 0)

    # Match the exact submitted command, wait/signal chain and presented image.
    s.call(18, 'QIQQIQ', queue, 1, _PTR, 1, 4, 0)
    s.fields('I5QI', 1, _PTR, 1, waits[0], _PTR, 1, 1024 if original else _TRANSFER)
    s.fields('I3QI3QQI', 1, _PTR, 1, cmd, 1, _PTR, 1, done, fence, 0)
    s.call(157, 'QQIQI3QI3Q', queue, _PTR, 1000001001, 0, 1, _PTR, 1, done,
           1, _PTR, 1, swap)
    s.fields('QQIQI', _PTR, 1, index, 0, 0)
    s.call(20, 'QI', device, 0)
    if original:
        s.call(41, 'QQQ', device, done, 0)
        s.call(36, 'QQQ', device, fence, 0)
        s.call(89, 'QQIQQ4Q', device, pool, count, _PTR, count, *cmds)
        s.call(20, 'QI', device, 0)
    else:
        waits.append(done)
    for sem in waits:
        s.call(41, 'QQQ', device, sem, 0)
    for fence in fences:
        s.call(36, 'QQQ', device, fence, 0)
    s.call(154, 'QQQ', device, swap, 0)
    s.call(148, 'QQQ', instance, surface, 0)
    s.call(86, 'QQQ', device, pool, 0)
    s.call(12, 'QQ', device, 0)
    s.call(1, 'QQ', instance, 0)
    s.require(s.pos == len(s.data), 'unexpected trailing commands')
    return width, height, color


def run(part: bytes) -> tuple[int, int, bytes]:
    """Replay one frame and return its width, height and packed RGBA8 readback."""
    width, height, color = _decode(part)
    executable = Path(__file__).resolve().parent / 'native' / 'mtk-clear'
    try:
        result = subprocess.run([executable], input=struct.pack('<II4f', width, height, *color),
                                capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'cannot run Vulkan clear player: {exc}') from exc
    if result.returncode or len(result.stdout) != width * height * 4:
        raise ValueError(f'Vulkan clear failed: {result.stderr.decode(errors="replace").strip()}')
    return width, height, result.stdout
