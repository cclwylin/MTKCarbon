"""Decode one headless GLSL Sascha triangle frame into native replay inputs.

The original profile uses two staging copies, two persistent uniform mappings
and five swapchain images. The normalized writer uses inline updates instead.
No serialized pointer, shader other than the pinned pair or host path is used
as an instruction to the replay process.
"""
import hashlib
import math
from pathlib import Path
import struct
import subprocess

from reader import blocks, u32, u64, unpack
from triangle_writer import SHADERS, encode


_SHADER_SIZES = (1372, 500)
_EXTENT = (160, 90)
_HEADER = struct.Struct('<II4fI2I')


def _require(ok, what):
    if not ok:
        raise ValueError(f'unsupported or malformed triangle {what}')


def _inputs(clear, count, vertices, indices, uniform, shaders):
    _require(count in (0, 3), 'index count')
    _require((len(vertices), len(indices), len(uniform)) == (72, 12, 192), 'buffer sizes')
    _require(max(unpack(indices, 0, '3I')) < 3, 'vertex index')
    floats = clear + unpack(vertices, 0, '18f') + unpack(uniform, 0, '48f')
    _require(all(map(math.isfinite, floats)), 'floating-point input')
    _require(tuple(map(len, shaders)) == _SHADER_SIZES and
             tuple(hashlib.sha256(s).hexdigest() for s in shaders) == SHADERS, 'GLSL modules')
    return (_HEADER.pack(*_EXTENT, *clear, count, *_SHADER_SIZES) +
            vertices + indices + uniform + b''.join(shaders))


# (opcode without the Vulkan bit, serialized byte length). The fixed lengths
# of extension lists and hardware queries are specific to the tested lavapipe
# build. Check every boundary, including teardown, before interpreting data.
_QUEUE_INFO = [(6, 32), (6, 64)]
_FENCES = [(35, 64)] * 2 + [(40, 64)] * 7
_ALLOC = (0x20000015, 80)
_BUFFER = [(0x20000032, 100), (0x20002, 60), (28, 48), _ALLOC]
_BIND = (29, 40)
_MAP = (23, 60)
_UPDATE = 0x20003


def _staging(size):
    return _BUFFER + [_MAP, (_UPDATE, 28 + size), (24, 20), _BIND] + _BUFFER + [_BIND]


_SETUP = (
    [(0x20007, 5956), (0, 296), (0x20000, 42704), (2, 36), (2, 52)] +
    [(5, 888), (8, 240), (7, 492)] * 2 + _QUEUE_INFO + [(16, 44), (16, 41592)] * 2 +
    [(11, 424), (85, 68), (17, 36), (9, 36), (351, 64)] + _QUEUE_INFO +
    [(149, 40), (151, 44), (151, 68), (85, 68), (150, 84), (152, 44), (152, 60),
     (0x20000099, 144), (155, 44), (155, 92)] + [(57, 116)] * 5 + [(88, 84)] +
    _FENCES + [(54, 124), (0x20001, 60), (30, 48), _ALLOC, (31, 40), (57, 116),
               (82, 336), (61, 80)] + [(80, 120)] * 5 + _FENCES + [(85, 68), (88, 84)])
_UPLOADS = (
    _staging(72) + _staging(12) +
    [(88, 76), (90, 48), (112, 72), (112, 72), (91, 16), (35, 64), (18, 116),
     (39, 56), (36, 28), (89, 48)] + [(51, 28), (22, 28)] * 2 +
    (_BUFFER + [_BIND, _MAP]) * 2 + [(72, 108), (74, 96)] + [(77, 96), (79, 136)] * 2)
_FRAME = [(68, 104), (59, 1460), (59, 588), (65, 836), (60, 28), (60, 28),
          (39, 56), (37, 44), (0x2000009c, 60), (92, 20), (90, 48), (133, 120),
          (94, 60), (95, 52), (103, 68), (93, 24), (105, 68), (104, 32),
          (107, 32), (135, 12), (91, 16), (_UPDATE, 220), (18, 160), (157, 120)]
_CLEANUP = (
    [(20, 16)] +
    [(op, 28) for op in ([67, 69, 73, 51, 22, 51, 22, 86] + [41] * 7 +
                         [36, 51, 22] * 2 + [58] * 5 + [154, 148, 75])] +
    [(89, 56)] +
    [(op, 28) for op in ([83] + [81] * 5 + [58, 55, 22, 62, 86, 36, 36] + [41] * 7 + [86])] +
    [(12, 20), (1, 20)])


def _records(code, schema):
    records = []
    p = 0
    for op, size in schema:
        _require(p + size <= len(code) and u32(code, p) == (0x04000000 | op),
                 f'call {len(records)} at 0x{p:x}')
        records.append(code[p:p+size])
        p += size
    _require(p == len(code), 'trailing calls')
    return records


# r[n] below is the zero-based call ordinal, including internal records.
# Holds only after checking the entire corresponding schema in _records.
def _buffer(r, start, bind, size, usage):
    create, _, requirements, alloc = r[start:start+4]
    buf, mem = u64(create, 84), u64(alloc, 64)
    _require(buf and mem and unpack(create, 20, 'IQIQI') == (12, 0, 0, size, usage) and
             not u32(create, 80) and not u32(alloc, 60) and u64(alloc, 32) >= size and
             u64(requirements, 12) == buf and u64(requirements, 28) == size and
             unpack(r[bind], 12, 'QQQI') == (buf, mem, 0, 0),
             'buffer binding')
    return buf, mem


def _mapped(mapping, update, mem, size):
    ptr = u64(mapping, 52)
    _require(ptr and unpack(mapping, 12, 'QQQ') == (mem, 0, size) and
             not u32(mapping, 48) and unpack(update, 4, 'QQQ') == (ptr, 0, size),
             'mapped write')
    return update[28:]


def _copy(r, start, copy, size, usage, binding):
    src, mem = _buffer(r, start, start+7, size, 1)
    dst, _ = _buffer(r, start+8, start+12, size, usage)
    _require(src != dst and dst == binding and u64(r[start+6], 12) == mem and
             unpack(copy, 12, 'QQI') == (src, dst, 1) and
             unpack(copy, 40, 'QQQQ') == (1, 0, 0, size), 'staging copy')
    return _mapped(r[start+4], r[start+5], mem, size)


def _presentation(r):
    swap, images, acquire, submit, present = r[31], r[33], r[139], r[153], r[154]
    handle, image = u64(swap, 132), u32(acquire, 56)
    _require(handle and unpack(swap, 44, '6I') == (5, 37, 0, *_EXTENT, 1) and
             u64(images, 12) == u64(acquire, 12) == u64(present, 80) == handle and
             u64(images, 44) == 5 and image < 5 and u32(present, 104) == image and
             not any(u32(c, pos) for c, pos in ((swap, 128), (images, 36),
                                                 (acquire, 52), (present, 116))), 'swapchain')
    view, framebuffer, render = r[34+image], r[57+image], r[142]
    _require(u64(images, 52+image*8) == u64(view, 36) and
             unpack(view, 44, '11I') == (1, 37, 3, 4, 5, 6, 1, 0, 1, 0, 1) and
             unpack(r[49], 36, '8I') == (1, 130, *_EXTENT, 1, 1, 1, 1) and
             u64(r[49], 116) == u64(r[54], 36) and u32(r[54], 48) == 130 and
             u64(view, 108) == u64(framebuffer, 64) and u64(r[54], 108) == u64(framebuffer, 72)
             and unpack(framebuffer, 80, 'III') == (*_EXTENT, 1) and
             u64(framebuffer, 112) == u64(render, 40) and
             u64(r[55], 328) == u64(framebuffer, 36) == u64(render, 32) and
             unpack(r[55], 60, 'IIII') == (37, 1, 1, 0) and
             unpack(r[55], 96, 'III') == (130, 1, 1) and
             unpack(r[55], 188, 'II') == (0, 2) and
             unpack(r[55], 212, 'II') == (1, 3), 'framebuffer')
    queue = u64(r[19], 28)
    _require(queue and all(u64(c, 4) == queue for c in (r[105], submit, present)) and
             u64(acquire, 28) == u64(submit, 64) and u64(submit, 140) == u64(present, 52) and
             not u32(r[105], 112) and not u32(submit, 156), 'queue submission')
    for start, end, cmd in ((100, 103, u64(r[105], 84)), (141, 151, u64(submit, 112))):
        _require(cmd and all(u64(c, 4) == cmd for c in r[start:end+1]) and
                 not u32(r[start], -4) and not u32(r[end], -4), 'command buffer')
    _require(all(unpack(c, 12, 'II') == (0, 1) and u64(c, 28) == 1
                 for c in (r[143], r[144], r[147])), 'dynamic array count')
    _require(unpack(render, 48, '5I') == (0, 0, *_EXTENT, 2) and u64(render, 76) == 2 and
             unpack(render, 100, 'fI') == (1, 0) and
             unpack(r[143], 36, '6f') == (0, 0, *_EXTENT, 0, 1) and
             unpack(r[144], 36, '4I') == (0, 0, *_EXTENT), 'viewport or clear')
    return unpack(render, 84, '4f')


def _pipeline(r):
    pipeline = r[134]
    layout = u64(r[131], 96)
    _require(layout and u64(pipeline, 768) == u64(r[145], 16) == layout and
             u64(pipeline, 776) == u64(r[142], 32) and
             u64(pipeline, 828) == u64(r[146], 16) and not u32(pipeline, 816) and
             u32(pipeline, 20) == u64(pipeline, 32) == u64(pipeline, 820) == 1 and
             u32(pipeline, 56) == u64(pipeline, 68) == 2 and not u32(pipeline, 784),
             'graphics pipeline')
    # Triangle list, position and color vec3 attributes at offsets 0 and 12.
    _require(u32(pipeline, 212) == u64(pipeline, 224) == 1 and
             unpack(pipeline, 232, '3I') == (0, 24, 0) and
             u32(pipeline, 244) == u64(pipeline, 256) == 2 and
             unpack(pipeline, 264, '8I') == (0, 0, 106, 0, 1, 0, 106, 12) and
             unpack(pipeline, 320, 'IIQ') == (3, 0, 0), 'vertex input')
    # Dynamic viewport/scissor, solid fill, no culling, single sample,
    # less-or-equal depth test, no stencil or blending, RGBA write mask.
    _require(unpack(pipeline, 360, 'IQIQ') == (1, 0, 1, 0) and
             unpack(pipeline, 408, '6I') == (0,) * 6 and
             unpack(pipeline, 472, 'II') == (1, 0) and
             unpack(pipeline, 524, '5I') == (1, 1, 3, 0, 0) and
             not u32(pipeline, 632) and not u32(pipeline, 660) and u32(pipeline, 688) == 15 and
             unpack(pipeline, 752, 'QII') == (2, 0, 1), 'rasterization state')
    shaders = []
    for module, size, stage, pos in zip(r[132:134], _SHADER_SIZES, (1, 16), (92, 148)):
        _require(u64(module, 36) == size and u64(module, 52) * 4 == size and
                 u32(module, -12) == 0 and u64(module, -8) and
                 unpack(pipeline, pos, 'IQ') == (stage, u64(module, -8)) and
                 pipeline[pos+20:pos+32] == struct.pack('<Q4s', 4, b'main'), 'shader stage')
        shaders.append(module[60:60+size])
    return shaders


def _original(code):
    r = _records(code, _SETUP + _UPLOADS + _FRAME + _CLEANUP)
    clear, shaders = _presentation(r), _pipeline(r)
    _require(not u32(r[146], 12) and
             unpack(r[147], 52, 'QQ') == (1, 0) and unpack(r[148], 20, 'QI') == (0, 1) and
             unpack(r[149], 16, '4I') == (1, 0, 0, 0), 'indexed draw')
    vertices = _copy(r, 73, r[101], 72, 130, u64(r[147], 36))
    indices = _copy(r, 86, r[102], 12, 66, u64(r[148], 12))
    # The first frame uses descriptor set zero. Mapped pointer tokens can be
    # reused immediately after unmap, so associate each update with its lifetime.
    buf, mem = _buffer(r, 113, 117, 192, 16)
    _require(unpack(r[125], 56, '4I') == (0, 6, 1, 1) and
             u64(r[125], 100) == u64(r[127], 60) == u64(r[131], 56) and
             u64(r[127], 88) == u64(r[128], 44) == u64(r[145], 48) and
             unpack(r[128], 52, '4I') == (0, 0, 1, 6) and
             unpack(r[145], 24, 'II') == (0, 1) and u64(r[145], 40) == 1 and
             unpack(r[128], 92, 'QQQ') == (buf, 0, 192), 'uniform descriptor')
    uniform = _mapped(r[118], r[152], mem, 192)
    return _inputs(clear, u32(r[149], 12), vertices, indices, uniform, shaders)


_NORMALIZED = (
    [(0, 168), (0x20000, 1700), (2, 52), (11, 200), (17, 36), (85, 68), (351, 64),
     (0x20000099, 156), (155, 44), (155, 84), (40, 64), (40, 64), (88, 76),
     (0x2000009c, 60), (57, 116), (82, 264), (80, 112)] +
    [(0x20000032, 100), (0x20002, 60), _ALLOC, _BIND] * 3 +
    [(74, 96), (72, 108), (68, 104), (77, 96), (79, 136),
     (59, 1460), (59, 588), (65, 736), (60, 28), (60, 28), (90, 48),
     (117, 124), (117, 64), (117, 244), (126, 88), (133, 104),
     (94, 60), (95, 52), (103, 68), (93, 24), (105, 68), (104, 32), (107, 32),
     (135, 12), (91, 16), (18, 160), (157, 120), (20, 16)] +
    [(op, 28) for op in (67, 81, 83, 58, 75, 69, 73, 51, 22, 51, 22, 51, 22)] +
    [(20, 16), (41, 28), (41, 28), (154, 28), (148, 28), (86, 28), (12, 20), (1, 20)])


def decode(part: bytes) -> bytes:
    """Return checked input bytes for native/mtk-triangle from a calls part."""
    _require(len(part) <= 1 << 20, 'part size')
    meta, spans = blocks(part)
    code = b''.join(part[start:end] for start, end in spans)
    if meta['build'] != 'MTKCarbon':
        return _original(code)
    r = _records(code, _NORMALIZED)
    shaders = [module[60:-28] for module in r[34:36]]
    payload = _inputs(unpack(r[44], 84, '4f'), u32(r[51], 12),
                      r[40][52:], r[41][52:], r[42][52:], shaders)
    # Normalized pointer tokens and state are deterministic. Check all fields,
    # including resource bindings, against the independently decoded operands.
    _require(part == encode(payload), 'normalized state')
    return payload


def run(part: bytes) -> tuple[int, int, bytes]:
    """Replay the checked triangle with the local Vulkan worker."""
    payload = decode(part)
    worker = Path(__file__).resolve().parent / 'native' / 'mtk-triangle'
    try:
        result = subprocess.run([worker], input=payload, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'cannot run mtk-triangle: {exc}') from exc
    if result.returncode:
        raise ValueError('triangle replay failed: ' + result.stderr.decode(errors='replace').strip())
    _require(len(result.stdout) == _EXTENT[0] * _EXTENT[1] * 4, 'RGBA output size')
    return *_EXTENT, result.stdout
