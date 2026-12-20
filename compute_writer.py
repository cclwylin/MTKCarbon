"""Encode the one-buffer Fibonacci dispatch in Sascha Willems' computeheadless.

Replace both staging copies by a direct buffer update and a host-visible result.
The specialization constant and the 32-element storage layout are shader-specific.
"""
from hashlib import sha256
from struct import unpack
from zipfile import ZIP_DEFLATED, ZipFile

from writer import DEVICE, INSTANCE, POOL, PTR, QUEUE, buffer, call, metadata, pack, setup

# SaschaWillems/Vulkan shaders/glsl/computeheadless/headless.comp.spv
SHADER_SHA256 = 'd27a4fa7c7fc7dca086f0ceecbb8a3fb1463348537691352514b1bcab5ce3b8b'
STORAGE, MEMORY = 0x100000, 0x100001
CMD = 0x200000
DESCRIPTOR_POOL, SET_LAYOUT, SET, LAYOUT, MODULE, PIPELINE = range(10, 16)
STORAGE_BUFFER = 7  # VkDescriptorType
COMPUTE = 0x20      # VkShaderStageFlagBits


def _descriptors(size):
    # All create operations end in NULL allocator, output pointer, VkResult, handle.
    def result(handle):
        return pack('QQIQ', 0, PTR, 0, handle)

    data = call(74, 'QQIQIIIQQII', DEVICE, PTR, 33, 0, 0, 1, 1, PTR, 1,
                STORAGE_BUFFER, 1) + result(DESCRIPTOR_POOL)
    data += call(72, 'QQIQIIQQIIIIQ', DEVICE, PTR, 32, 0, 0, 1, PTR, 1,
                 0, STORAGE_BUFFER, 1, COMPUTE, 0) + result(SET_LAYOUT)
    data += call(68, 'QQIQIIQQQIQ', DEVICE, PTR, 30, 0, 0, 1, PTR, 1,
                 SET_LAYOUT, 0, 0) + result(LAYOUT)
    data += call(77, 'QQIQQIQQQQIQQ', DEVICE, PTR, 34, 0, DESCRIPTOR_POOL,
                 1, PTR, 1, SET_LAYOUT, PTR, 0, 1, SET)
    # VkWriteDescriptorSet, binding 0, one VkDescriptorBufferInfo.
    data += call(79, 'QIQQIQQIIII', DEVICE, 1, PTR, 1, 35, 0, SET,
                 0, 0, 1, STORAGE_BUFFER)
    data += pack('QQQQQQQIQ', 0, PTR, 1, STORAGE, 0, size, 0, 0, 0)
    return data


def _pipeline(shader, elements):
    # The module stores a byte count followed by an array counted in uint32s.
    data = call(59, 'QQIQIQQQ', DEVICE, PTR, 16, 0, 0, len(shader), PTR, len(shader) // 4)
    data += shader + pack('QQIQ', 0, PTR, 0, MODULE)
    data += call(66, 'QQIQQIQI', DEVICE, 0, 1, PTR, 1, 29, 0, 0)
    data += pack('IQIIQQQ4s', 18, 0, 0, COMPUTE, MODULE, PTR, 4, b'main')
    # VkSpecializationInfo, constant ID 0 = BUFFER_ELEMENTS.
    data += pack('QIQQIIQQQQI', PTR, 1, PTR, 1, 0, 0, 4, 4, PTR, 4, elements)
    data += pack('QQIQQIQQ', LAYOUT, 0, 0, 0, PTR, 0, 1, PIPELINE)
    return data


def _barrier(src_stage, dst_stage, src_access, dst_access):
    return call(126, 'QIIIIQQIQIIIQIQ', CMD, src_stage, dst_stage, 0,
                1, PTR, 1, 46, 0, src_access, dst_access, 0, 0, 0, 0)


def _dispatch(groups, initial):
    size = len(initial)
    data = call(88, 'QQIQQIIQIQQ', DEVICE, PTR, 40, 0, POOL, 0, 1, PTR, 0, 1, CMD)
    data += call(90, 'QQIQIQI', CMD, PTR, 42, 0, 0, 0, 0)
    data += call(117, 'QQQQQQ', CMD, STORAGE, 0, size, PTR, size) + initial
    data += _barrier(0x1000, 0x800, 0x1000, 0x60)  # transfer write -> shader read/write
    data += call(93, 'QIQ', CMD, 1, PIPELINE)
    data += call(103, 'QIQIIQQQIQ', CMD, 1, LAYOUT, 0, 1, PTR, 1, SET, 0, 0)
    data += call(110, 'QIII', CMD, *groups)
    data += _barrier(0x800, 0x4000, 0x40, 0x2000)  # shader write -> host read
    data += call(91, 'QI', CMD, 0)
    data += call(18, 'QIQQIQIQQIQQQIQQI', QUEUE, 1, PTR, 1, 4, 0, 0, 0, 0, 1,
                 PTR, 1, CMD, 0, 0, 0, 0)
    data += call(19, 'QI', QUEUE, 0)
    # Host-coherent memory is now readable. The output pointer is a trace token.
    data += call(23, 'QQQQIQIQ', DEVICE, MEMORY, 0, size, 0, PTR, 0, 0x300000)
    data += call(24, 'QQ', DEVICE, MEMORY)
    return data


def encode(shader: bytes, groups: tuple[int, int, int], initial: bytes) -> bytes:
    """Return one PVRT.SLE part for the supported 32-element workload."""
    if sha256(shader).hexdigest() != SHADER_SHA256:
        raise ValueError('expected the computeheadless GLSL Fibonacci SPIR-V module')
    if tuple(groups) != (32, 1, 1) or len(initial) != 128:
        raise ValueError('expected 32x1x1 groups and 128 bytes of initial storage')
    if max(unpack('<32I', initial)) > 65536:
        raise ValueError('excessive loop bound for Fibonacci shader')
    code = setup() + buffer(STORAGE, len(initial), usage=0x23)
    code += _descriptors(len(initial)) + _pipeline(shader, len(initial) // 4)
    code += _dispatch(groups, initial)
    for opcode, handle in ((86, POOL), (67, PIPELINE), (60, MODULE), (75, DESCRIPTOR_POOL),
                           (69, LAYOUT), (73, SET_LAYOUT), (51, STORAGE), (22, MEMORY)):
        code += call(opcode, 'QQQ', DEVICE, handle, 0)
    code += call(12, 'QQ', DEVICE, 0) + call(1, 'QQ', INSTANCE, 0)
    return metadata() + pack('I', len(code)) + code


def write(path, shader: bytes, groups: tuple[int, int, int], initial: bytes):
    payload = encode(shader, groups, initial)
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('0.calls.pvrcbn.part', payload)
