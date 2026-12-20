"""Encode one headless, single-queue Vulkan clear and present for Carbon 0.17."""
import math
from zipfile import ZipFile, ZIP_DEFLATED

from writer import INSTANCE, DEVICE, QUEUE, POOL, PTR, setup, metadata, pack, call

# Logical handles in this trace only. The acquire chooses the first image.
SURFACE, SWAPCHAIN, READY, DONE, CMD = 6, 7, 8, 9, 10
IMAGES = (11, 12, 13, 14)
COLOR_RANGE = (1, 0, 1, 0, 1)  # color aspect, mip 0, array layer 0
TRANSFER, BOTTOM = 4096, 8192
TRANSFER_WRITE = 4096
TRANSFER_DST, PRESENT_SRC = 7, 1000001002
IGNORED = 0xffffffff


def _swapchain(width, height):
    # vkCreateHeadlessSurfaceEXT and vkCreateSwapchainKHR. Use RGBA8 UNORM,
    # one layer, transfer destination + color attachment, exclusive sharing.
    data = call(351, 'QQIQIQQIQ', INSTANCE, PTR, 1000256000, 0, 0, 0, PTR, 0, SURFACE)
    data += call(0x20000099, 'QQIQIQ', DEVICE, PTR, 1000001000, 0, 0, SURFACE)
    data += pack('9IQQI', 4, 37, 0, width, height, 1, 18, 0, 1, PTR, 1, 0)
    # The extended create record appends the actual image count.
    data += pack('4IQQQIQI', 1, 1, 1, 0, 0, 0, PTR, 0, SWAPCHAIN, 4)
    data += call(155, '4QII', DEVICE, SWAPCHAIN, PTR, 0, 0, 4)
    data += call(155, '4QIIQ4Q', DEVICE, SWAPCHAIN, PTR, PTR, 0, 4, 4, *IMAGES)
    for semaphore in (READY, DONE):
        data += call(40, 'QQIQIQQIQ', DEVICE, PTR, 9, 0, 0, 0, PTR, 0, semaphore)
    data += call(88, 'QQIQQIIQIQQ', DEVICE, PTR, 40, 0, POOL, 0, 1, PTR, 0, 1, CMD)
    data += call(0x2000009c, '6QII', DEVICE, SWAPCHAIN, (1 << 64) - 1, READY, 0, PTR, 0, 0)
    return data


def _barrier(src_access, dst_access, old, new, dst_stage):
    data = call(126, 'Q4IQIQIQQ', CMD, TRANSFER, dst_stage, 0, 0, 0, 0, 0, 1, PTR, 1)
    data += pack('IQ6IQ5I', 45, 0, src_access, dst_access, old, new,
                 IGNORED, IGNORED, IMAGES[0], *COLOR_RANGE)
    return data


def _clear(rgba):
    data = call(90, 'QQIQIQI', CMD, PTR, 42, 0, 1, 0, 0)
    data += _barrier(0, TRANSFER_WRITE, 0, TRANSFER_DST, TRANSFER)
    data += call(119, 'QQIQ4fIQQ5I', CMD, IMAGES[0], TRANSFER_DST, PTR, *rgba,
                 1, PTR, 1, *COLOR_RANGE)
    data += _barrier(TRANSFER_WRITE, 0, TRANSFER_DST, PRESENT_SRC, BOTTOM)
    data += call(91, 'QI', CMD, 0)

    # Wait for acquisition at the transfer stage. Present waits on completion.
    data += call(18, 'QIQQIQ', QUEUE, 1, PTR, 1, 4, 0)
    data += pack('I5QI', 1, PTR, 1, READY, PTR, 1, TRANSFER)
    data += pack('I3QI3QQI', 1, PTR, 1, CMD, 1, PTR, 1, DONE, 0, 0)
    data += call(157, 'QQIQI3QI3Q', QUEUE, PTR, 1000001001, 0, 1, PTR, 1, DONE,
                 1, PTR, 1, SWAPCHAIN)
    data += pack('QQIQI', PTR, 1, 0, 0, 0)
    return data


def _teardown():
    data = call(20, 'QI', DEVICE, 0)
    for semaphore in (READY, DONE):
        data += call(41, 'QQQ', DEVICE, semaphore, 0)
    data += call(154, 'QQQ', DEVICE, SWAPCHAIN, 0)
    data += call(148, 'QQQ', INSTANCE, SURFACE, 0)
    data += call(86, 'QQQ', DEVICE, POOL, 0)
    data += call(12, 'QQ', DEVICE, 0) + call(1, 'QQ', INSTANCE, 0)
    return data


def write(path, width, height, rgba):
    """Normalize one captured RGBA8 full-surface clear into a standalone ZIP."""
    if not all(isinstance(n, int) and 1 <= n <= 4096 for n in (width, height)):
        raise ValueError('clear dimensions must be integers from 1 through 4096')
    if len(rgba) != 4 or not all(math.isfinite(c) and abs(c) <= 3.40282347e38 for c in rgba):
        raise ValueError('expected four finite float32 color components')
    data = setup(instance_extensions=('VK_KHR_surface', 'VK_EXT_headless_surface'),
                 device_extensions=('VK_KHR_swapchain',))
    data += _swapchain(width, height) + _clear(rgba) + _teardown()
    with ZipFile(path, 'w', ZIP_DEFLATED) as z:
        z.writestr('0.calls.pvrcbn.part', metadata() + pack('I', len(data)) + data)
