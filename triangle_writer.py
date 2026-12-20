"""Encode the first indexed draw of the GLSL Sascha triangle on a headless surface.

Use one color attachment and upload the captured arrays directly. The original
draw contains a single triangle, so there is no occluded geometry that needs
a depth attachment. This profile uses the same RGBA8 UNORM format as lavapipe.
"""
from hashlib import sha256
from math import isfinite
from pathlib import Path
from struct import unpack, unpack_from
from zipfile import ZIP_DEFLATED, ZipFile

from clear_writer import CMD, DONE, IMAGES, READY, SWAPCHAIN, _swapchain, _teardown
from writer import DEVICE, PTR, QUEUE, buffer, call, metadata, pack, setup


# SaschaWillems/Vulkan shaders/glsl/triangle/triangle.{vert,frag}.spv
SHADERS = ('1bb36c846173e2b44e4608ab139a8e24d0cc54f0c59d89b0dd2b0613c55dc4b8',
           'b558b35e356673ce4b4dcf9890907e3f16382878278f940649589c8ec9f7d416')
VIEW, RENDER_PASS, FRAMEBUFFER, PIPELINE = range(21, 25)
DESCRIPTOR_POOL, SET_LAYOUT, SET, LAYOUT = range(25, 29)
VERTEX, INDEX, UNIFORM = 100, 102, 104  # each allocation uses the next handle
UNIFORM_BUFFER = 6
VERTEX_STAGE = 1
COLOR_OUTPUT = 0x400


def _result(handle):
    return pack('QQIQ', 0, PTR, 0, handle)


def _target(width, height):
    # Image view of the one acquired swapchain image. Identity swizzles.
    code = call(57, 'QQIQIQ11I', DEVICE, PTR, 15, 0, 0, IMAGES[0], 1, 37,
                0, 0, 0, 0, 1, 0, 1, 0, 1) + _result(VIEW)

    # One clear/store attachment, initially undefined, final layout PRESENT_SRC.
    code += call(82, 'QQIQIIQQ', DEVICE, PTR, 38, 0, 0, 1, PTR, 1)
    code += pack('9I', 0, 37, 1, 1, 0, 2, 1, 0, 1000001002)
    # One subpass with attachment 0 in COLOR_ATTACHMENT_OPTIMAL.
    code += pack('IQQIIIQ', 1, PTR, 1, 0, 0, 0, 0)
    code += pack('IQQIIQQIQ', 1, PTR, 1, 0, 2, 0, 0, 0, 0)
    code += pack('IQQ7I', 1, PTR, 1, 0xffffffff, 0, COLOR_OUTPUT, COLOR_OUTPUT,
                 0, 0x180, 0) + _result(RENDER_PASS)
    code += call(80, 'QQIQIQIQQQIII', DEVICE, PTR, 37, 0, 0, RENDER_PASS,
                 1, PTR, 1, VIEW, width, height, 1) + _result(FRAMEBUFFER)
    return code


def _descriptors():
    # The vertex shader reads projection, model and view from set 0, binding 0.
    code = call(74, 'QQIQIIIQQII', DEVICE, PTR, 33, 0, 0, 1, 1, PTR, 1,
                UNIFORM_BUFFER, 1) + _result(DESCRIPTOR_POOL)
    code += call(72, 'QQIQIIQQIIIIQ', DEVICE, PTR, 32, 0, 0, 1, PTR, 1,
                 0, UNIFORM_BUFFER, 1, VERTEX_STAGE, 0) + _result(SET_LAYOUT)
    code += call(68, 'QQIQIIQQQIQ', DEVICE, PTR, 30, 0, 0, 1, PTR, 1,
                 SET_LAYOUT, 0, 0) + _result(LAYOUT)
    code += call(77, 'QQIQQIQQQQIQQ', DEVICE, PTR, 34, 0, DESCRIPTOR_POOL,
                 1, PTR, 1, SET_LAYOUT, PTR, 0, 1, SET)
    code += call(79, 'QIQQIQQIIII', DEVICE, 1, PTR, 1, 35, 0, SET, 0, 0, 1, UNIFORM_BUFFER)
    code += pack('QQQQQQQIQ', 0, PTR, 1, UNIFORM, 0, 192, 0, 0, 0)
    return code


VERT_MODULE, FRAG_MODULE = 0x260001, 0x260002


def _module(shader, handle):
    # codeSize is bytes, pCode is counted in 32-bit words.
    data = call(59, 'QQIQIQQQ', DEVICE, PTR, 16, 0, 0, len(shader), PTR, len(shader) // 4)
    return data + shader + _result(handle)


def _stage(stage, module):
    # VkPipelineShaderStageCreateInfo, no specialization constants.
    return pack('IQIIQQQ4sQ', 18, 0, 0, stage, module, PTR, 4, b'main', 0)


def _state(stype):
    # Pointer token, sType, pNext, flags.
    return pack('QIQI', PTR, stype, 0, 0)


def _pipeline(vert: bytes, frag: bytes, render_pass: int, layout: int,
             handle: int, cache: int = 0, *, depth=False, clockwise_backface=False) -> bytes:
    """Create two modules and a single graphics pipeline, then release the modules."""
    data = _module(vert, VERT_MODULE) + _module(frag, FRAG_MODULE)
    data += call(65, 'QQIQQIQIIQQ', DEVICE, cache, 1, PTR, 1, 28, 0, 0, 2, PTR, 2)
    data += _stage(1, VERT_MODULE) + _stage(16, FRAG_MODULE)

    # Binding 0, 24-byte stride, per-vertex. Position and color are R32G32B32_SFLOAT.
    data += _state(19) + pack('IQQ3I', 1, PTR, 1, 0, 24, 0)
    data += pack('IQQ4I4I', 2, PTR, 2, 0, 0, 106, 0, 1, 0, 106, 12)
    data += _state(20) + pack('IIQ', 3, 0, 0)  # Triangle list, no restart or tessellation.
    data += _state(22) + pack('IQIQ', 1, 0, 1, 0)  # Dynamic viewport and scissor.
    cull, front_face = (2, 1) if clockwise_backface else (0, 0)
    data += _state(23) + pack('6I4f', 0, 0, 0, cull, front_face, 0, 0., 0., 0., 1.)
    data += _state(24) + pack('IIfQII', 1, 0, 0., 0, 0, 0)  # One sample per pixel.
    if depth:
        # renderheadless has three overlapping draws. Test/write depth using LESS_OR_EQUAL.
        data += _state(25) + pack('5I', 1, 1, 3, 0, 0)
        data += pack('14I2f', *([0] * 14), 0., 1.)  # Stencil and depth bounds disabled.
    else:
        data += pack('Q', 0)  # No depth/stencil attachment in the single triangle pass.
    data += _state(26) + pack('IIIQQ', 0, 0, 1, PTR, 1)
    data += pack('8I', 0, 0, 0, 0, 0, 0, 0, 15)  # No blending, write RGBA.
    data += pack('Q4f', 4, 0., 0., 0., 0.)
    data += _state(27) + pack('IQQII', 2, PTR, 2, 0, 1)  # VIEWPORT and SCISSOR.

    data += pack('QQIQi', layout, render_pass, 0, 0, 0)
    data += pack('QQIQQ', 0, PTR, 0, 1, handle)
    for module in (VERT_MODULE, FRAG_MODULE):
        data += call(60, 'QQQ', DEVICE, module, 0)
    return data


def _draw(width, height, clear, index_count, uploads):
    code = call(90, 'QQIQIQI', CMD, PTR, 42, 0, 1, 0, 0)
    for handle, contents in uploads:
        size = len(contents)
        code += call(117, 'QQQQQQ', CMD, handle, 0, size, PTR, size) + contents
    # Transfer writes become visible to index, vertex attribute and uniform reads.
    code += call(126, 'QIIIIQQIQIIIQIQ', CMD, 0x1000, 0x0c, 0, 1, PTR, 1, 46, 0,
                 0x1000, 0x0e, 0, 0, 0, 0)
    code += call(133, 'QQIQQQ5IQQ4fI', CMD, PTR, 43, 0, RENDER_PASS, FRAMEBUFFER,
                 0, 0, width, height, 1, PTR, 1, *clear, 0)
    code += call(94, 'QIIQQ6f', CMD, 0, 1, PTR, 1, 0., 0., width, height, 0., 1.)
    code += call(95, 'QIIQQ4I', CMD, 0, 1, PTR, 1, 0, 0, width, height)
    code += call(103, 'QIQIIQQQIQ', CMD, 0, LAYOUT, 0, 1, PTR, 1, SET, 0, 0)
    code += call(93, 'QIQ', CMD, 0, PIPELINE)
    code += call(105, 'QII6Q', CMD, 0, 1, PTR, 1, VERTEX, PTR, 1, 0)
    code += call(104, 'QQQI', CMD, INDEX, 0, 1)
    code += call(107, 'Q5I', CMD, index_count, 1, 0, 0, 0)
    return code + call(135, 'Q', CMD) + call(91, 'QI', CMD, 0)


def _present():
    code = call(18, 'QIQQIQ', QUEUE, 1, PTR, 1, 4, 0)
    code += pack('I5QI', 1, PTR, 1, READY, PTR, 1, COLOR_OUTPUT)
    code += pack('I3QI3QQI', 1, PTR, 1, CMD, 1, PTR, 1, DONE, 0, 0)
    code += call(157, 'QQIQI3QI3Q', QUEUE, PTR, 1000001001, 0, 1, PTR, 1, DONE,
                 1, PTR, 1, SWAPCHAIN)
    return code + pack('QQIQI', PTR, 1, 0, 0, 0) + call(20, 'QI', DEVICE, 0)


def encode(data: bytes) -> bytes:
    """Encode a validated first-frame triangle payload as one PVRT.SLE part."""
    if len(data) < 312:
        raise ValueError('truncated triangle input')
    width, height, *clear, count, vs, fs = unpack_from('<II4fI2I', data)
    if (width, height) != (160, 90) or count not in (0, 3) or len(data) != 312 + vs + fs:
        raise ValueError('expected a 160x90 single triangle with two shader modules')
    vertex, indices, uniform = data[36:108], data[108:120], data[120:312]
    if max(unpack('<3I', indices)) >= 3:
        raise ValueError('out-of-range triangle index')
    if not all(map(isfinite, (*clear, *unpack('<18f', vertex), *unpack('<48f', uniform)))):
        raise ValueError('non-finite triangle data')
    vert, frag = data[312:312+vs], data[312+vs:]
    if (sha256(vert).hexdigest(), sha256(frag).hexdigest()) != SHADERS:
        raise ValueError('expected pinned GLSL triangle shaders')
    code = setup(('VK_KHR_surface', 'VK_EXT_headless_surface'), ('VK_KHR_swapchain',))
    code += _swapchain(width, height) + _target(width, height)
    uploads = ((VERTEX, vertex), (INDEX, indices), (UNIFORM, uniform))
    for (handle, contents), usage in zip(uploads, (0x80, 0x40, 0x10)):
        code += buffer(handle, len(contents), usage | 2)  # TRANSFER_DST
    code += _descriptors()
    code += _pipeline(vert, frag, RENDER_PASS, LAYOUT, PIPELINE)
    code += _draw(width, height, clear, count, uploads) + _present()
    for op, handle in ((67, PIPELINE), (81, FRAMEBUFFER), (83, RENDER_PASS), (58, VIEW),
                       (75, DESCRIPTOR_POOL), (69, LAYOUT), (73, SET_LAYOUT)):
        code += call(op, 'QQQ', DEVICE, handle, 0)
    for handle, _ in uploads:
        code += call(51, 'QQQ', DEVICE, handle, 0) + call(22, 'QQQ', DEVICE, handle + 1, 0)
    code += _teardown()
    return metadata() + pack('I', len(code)) + code


def write(output: Path, data: bytes):
    part = encode(data)
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('0.calls.pvrcbn.part', part)
