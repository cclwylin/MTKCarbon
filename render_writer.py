"""Encode the Sascha Willems renderheadless GLSL pass in PVRT.SLE 0.17.

The profile uses the two original shaders, three independent transforms and
an offscreen color+depth framebuffer. Normalize staging uploads to updates
and read RGBA8 directly into a tightly packed host-visible buffer.
"""
from hashlib import sha256
from math import isfinite
from struct import unpack, unpack_from

import capture_zip

from triangle_writer import _pipeline, _result
from writer import DEVICE, INSTANCE, POOL, PTR, QUEUE, buffer, call, metadata, pack, setup

SHADERS = ('a92c2361d6dbe3b122794cc07161ed39270739395c15f5ee65ed6df275a5bbd2',
           'b558b35e356673ce4b4dcf9890907e3f16382878278f940649589c8ec9f7d416')
VERTEX, INDEX, RESULT = 10, 12, 14  # Each allocation uses the next handle.
COLOR, DEPTH = 20, 23             # Followed by memory and image view.
PASS, FRAME, LAYOUT, PIPELINE, CMD = range(30, 35)
RGBA8, D32_S8 = 37, 130
TRANSFER_SRC = 6


def _image(handle, width, height, fmt, usage, aspect):
    # Single mip/layer, 2D, optimal tiling. Lavapipe allocates 4 or 8 bytes per pixel.
    size = width * height * (4 if fmt == RGBA8 else 8)
    code = call(54, 'QQIQI', DEVICE, PTR, 14, 0, 0)
    code += pack('12IQI', 1, fmt, width, height, 1, 1, 1, 1, 0, usage, 0, 0, 0, 0)
    code += _result(handle)
    # Recorded VkMemoryRequirements2 for automatic image memory remapping.
    code += call(0x20001, 'QQIIQQQII', DEVICE, handle, 127, 1000146003, 0, size, 64, 1, 0)
    code += call(0x20000015, 'QQIQQIQQIQQ', DEVICE, PTR, 5, 0, size, 0, 0, PTR, 0, handle+1, 0)
    code += call(31, 'QQQQI', DEVICE, handle, handle+1, 0, 0)
    code += call(57, 'QQIQIQ11I', DEVICE, PTR, 15, 0, 0, handle, 1, fmt,
                 0, 0, 0, 0, aspect, 0, 1, 0, 1) + _result(handle+2)
    return code


def _framebuffer(w, h):
    code = _image(COLOR, w, h, RGBA8, 0x11, 1)  # COLOR_ATTACHMENT | TRANSFER_SRC
    code += _image(DEPTH, w, h, D32_S8, 0x20, 6)  # DEPTH_STENCIL_ATTACHMENT
    code += call(82, 'QQIQIIQQ', DEVICE, PTR, 38, 0, 0, 2, PTR, 2)
    # Both attachments are cleared. Store only color, then read it as transfer source.
    code += pack('9I', 0, RGBA8, 1, 1, 0, 2, 1, 0, TRANSFER_SRC)
    code += pack('9I', 0, D32_S8, 1, 1, 1, 2, 1, 0, 3)
    code += pack('IQQIIIQ', 1, PTR, 1, 0, 0, 0, 0)
    code += pack('IQQIIQQIIIQ', 1, PTR, 1, 0, 2, 0, PTR, 1, 3, 0, 0)
    # Color attachment writes must finish before the readback copy.
    code += pack('IQQ7I', 1, PTR, 1, 0, 0xffffffff, 0x400, 0x1000, 0x100, 0x800, 0)
    code += _result(PASS)
    code += call(80, 'QQIQIQI4QIII', DEVICE, PTR, 37, 0, 0, PASS,
                 2, PTR, 2, COLOR+2, DEPTH+2, w, h, 1) + _result(FRAME)
    return code


def _draw(w, h, clear, counts, vertices, indices, matrices):
    code = call(88, 'QQIQQIIQIQQ', DEVICE, PTR, 40, 0, POOL, 0, 1, PTR, 0, 1, CMD)
    code += call(90, 'QQIQIQI', CMD, PTR, 42, 0, 1, 0, 0)
    for handle, blob in ((VERTEX, vertices), (INDEX, indices)):
        code += call(117, 'QQQQQQ', CMD, handle, 0, len(blob), PTR, len(blob)) + blob
    code += call(126, 'QIIIIQQIQIIIQIQ', CMD, 0x1000, 4, 0, 1, PTR, 1, 46, 0,
                 0x1000, 6, 0, 0, 0, 0)
    code += call(133, 'QQIQQQ5IQQ4ff4I', CMD, PTR, 43, 0, PASS, FRAME,
                 0, 0, w, h, 2, PTR, 2, *clear, 1., 0, 0, 0, 0)
    code += call(94, 'QIIQQ6f', CMD, 0, 1, PTR, 1, 0., 0., w, h, 0., 1.)
    code += call(95, 'QIIQQ4I', CMD, 0, 1, PTR, 1, 0, 0, w, h)
    code += call(93, 'QIQ', CMD, 0, PIPELINE)
    code += call(105, 'QII6Q', CMD, 0, 1, PTR, 1, VERTEX, PTR, 1, 0)
    code += call(104, 'QQQI', CMD, INDEX, 0, 1)
    for i, count in enumerate(counts):
        code += call(132, 'QQ3IQQ', CMD, LAYOUT, 1, 0, 64, PTR, 64)
        code += matrices[i*64:(i+1)*64]
        code += call(107, 'Q5I', CMD, count, 1, 0, 0, 0)
    return code + call(135, 'Q', CMD)


def _readback(w, h):
    code = call(116, 'QQIQIQQ', CMD, COLOR, TRANSFER_SRC, RESULT, 1, PTR, 1)
    code += pack('Q12I', 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, w, h, 1)
    code += call(126, 'QIIIIQQIQIIIQIQ', CMD, 0x1000, 0x4000, 0, 1, PTR, 1, 46, 0,
                 0x1000, 0x2000, 0, 0, 0, 0)
    code += call(91, 'QI', CMD, 0)
    code += call(18, 'QIQQIQIQQIQQQIQQI', QUEUE, 1, PTR, 1, 4, 0, 0, 0, 0, 1,
                 PTR, 1, CMD, 0, 0, 0, 0)
    code += call(19, 'QI', QUEUE, 0)
    code += call(23, 'QQQQIQIQ', DEVICE, RESULT+1, 0, w*h*4, 0, PTR, 0, 0x300000)
    return code + call(24, 'QQ', DEVICE, RESULT+1)


def validate(payload: bytes):
    if len(payload) < 320:
        raise ValueError('truncated renderheadless payload')
    w, h, *clear, a, b, c, vs, fs = unpack_from('<II4f3I2I', payload)
    counts = (a, b, c)
    if (w, h) != (1024, 1024) or any(n not in (0, 3) for n in counts):
        raise ValueError('expected 1024x1024 with three triangle draws')
    vertices, indices, matrices = payload[44:116], payload[116:128], payload[128:320]
    if max(unpack('<3I', indices)) >= 3:
        raise ValueError('out-of-range renderheadless index')
    if not all(map(isfinite, (*clear, *unpack('<18f', vertices), *unpack('<48f', matrices)))):
        raise ValueError('non-finite renderheadless input')
    vert, frag = payload[320:320+vs], payload[320+vs:]
    if len(payload) != 320+vs+fs or (sha256(vert).hexdigest(), sha256(frag).hexdigest()) != SHADERS:
        raise ValueError('expected pinned GLSL renderheadless shaders')
    return w, h, clear, counts, vertices, indices, matrices, vert, frag


def encode(payload: bytes) -> bytes:
    w, h, clear, counts, vertices, indices, matrices, vert, frag = validate(payload)
    code = setup() + buffer(VERTEX, 72, 0x82) + buffer(INDEX, 12, 0x42)
    code += buffer(RESULT, w*h*4, 2) + _framebuffer(w, h)
    # No descriptors. One 64-byte vertex-stage push constant range.
    code += call(68, 'QQIQIIQIQQIII', DEVICE, PTR, 30, 0, 0, 0, 0, 1, PTR, 1, 1, 0, 64)
    code += _result(LAYOUT)
    code += _pipeline(vert, frag, PASS, LAYOUT, PIPELINE, depth=True, clockwise_backface=True)
    code += _draw(w, h, clear, counts, vertices, indices, matrices) + _readback(w, h)
    for op, handle in ((86, POOL), (67, PIPELINE), (69, LAYOUT), (81, FRAME), (83, PASS)):
        code += call(op, 'QQQ', DEVICE, handle, 0)
    for image in (COLOR, DEPTH):
        code += call(58, 'QQQ', DEVICE, image+2, 0)
        code += call(55, 'QQQ', DEVICE, image, 0)
        code += call(22, 'QQQ', DEVICE, image+1, 0)
    for handle in (VERTEX, INDEX, RESULT):
        code += call(51, 'QQQ', DEVICE, handle, 0) + call(22, 'QQQ', DEVICE, handle+1, 0)
    code += call(12, 'QQ', DEVICE, 0) + call(1, 'QQ', INSTANCE, 0)
    return metadata() + pack('I', len(code)) + code


def write(dest, payload: bytes, *, compression="zstd"):
    data = encode(payload)
    capture_zip.write(dest, [("0.calls.pvrcbn.part", len(data), [data])], compression,
                      deflate_level=6)
