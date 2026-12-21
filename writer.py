"""Independent PVRT.SLE 0.17 encoder for a normalized, single-queue transfer workload."""
import struct
from zipfile import ZipFile, ZIP_DEFLATED


def pack(fmt, *values):
    return struct.pack('<' + fmt, *values)


def field(tag, data):
    return pack('I', len(data) << 8 | tag) + data


def metadata(*, queue_wait_frames=False, process='MTKCarbon', system=None,
             filename=None, compression=None, align_buffers=False):
    # ABI width descriptors for the tested little-endian Linux x86-64 target.
    sizes = field(0, bytes.fromhex('0808f808fcf8fc04'))
    sizes += field(4, bytes([4, 4, 8, 4] + [8] * 58))
    info = field(2, b'0.17') + field(1, b'MTKCarbon')
    process = field(1, process.encode('utf-8', 'replace'))
    platform = field(2, field(1, system.encode('utf-8'))) if system else b''
    # 3/1/8 is the frame delimiter bitmask. Bit 6 advances the offscreen
    # frame after each vkQueueWaitIdle. Bit 1 selects vkQueuePresentKHR.
    settings = b''
    if compression is not None:
        codec = {'deflate': 1, 'zstd': 2}[compression]
        options = b''
        if filename:
            info += field(5, filename.removesuffix('.pvrcbn').encode('utf-8', 'replace'))
            info += field(6, pack('I', 0))
            options += field(1, filename.encode('utf-8', 'replace'))
        options += field(3, pack('I', 4))  # flush after each function
        options += field(4, b'\1') + field(5, bytes([codec])) + field(6, b'\0')
        options += field(8, pack('I', 64 if queue_wait_frames else 2))
        # By default use the native buffer alignments. The data logger
        # compares mapped memory snapshots and does not embed screenshots.
        filters = b''.join(field(i, b'\0') for i in (1, 2, 3, 4, 64, 66, 67))
        alignments = b''.join(
            field(i, pack('Q', 256 if align_buffers and i in (2, 3, 4) else 2**64 - 1))
            for i in range(1, 11)
        )
        config = (field(1, options) + field(3, field(60, pack('I', 0xffffffff))) +
                  field(4, filters) + field(5, alignments) +
                  field(7, field(1, b'\0') + field(2, pack('I', 1))) +
                  field(10, field(1, pack('I', 4))))
        settings = field(3, config)
    elif queue_wait_frames:
        settings = field(3, field(1, field(8, pack('I', 64))))
    body = (field(1, info) + settings + platform + field(7, process) +
            field(6, field(1, pack('Q', 1))) + field(5, sizes))
    return b'PVRT.SLE\xff\x00\x01\x00' + field(1, body + bytes(-len(body) % 4))


# Handles and pointer tokens are local to the serialized trace. No host pointers.
INSTANCE, PHYSICAL, DEVICE, QUEUE, POOL = 1, 2, 3, 4, 5
PTR = 0x10000


def call(index, fmt, *values):
    return pack('I' + fmt, 0x04000000 | index, *values)


def physical_device():
    # One CPU device, one queue family, one host coherent heap. No extensions.
    data = call(0x20000, 'QQQIQ', INSTANCE, 1, PHYSICAL, 104, 0)
    data += pack('IIQ', 122, 1000059001, 0)
    data += pack('5IQ256sQ16s', 1 << 22, 1, 0x10005, 0, 4, 256,
                 b'MTKCarbon CPU', 16, b'')
    limits = bytearray(560)
    for offset in (0x2c, 0x148, 0x150, 0x158, 0x160, 0x204, 0x20c, 0x214):
        struct.pack_into('<Q', limits, offset, 64)
    # Array dimensions are present on the wire even for fixed-length fields.
    for offset in (0xd8, 0xf0, 0x124, 0x134, 0x1d4, 0x1e4):
        struct.pack_into("<Q", limits, offset, 3 if offset < 0x100 else 2)
    data += limits
    data += pack('IIQ', 123, 1000059006, 0)
    data += pack('IQII', 1, 32, 15, 0) + bytes(31 * 8)
    data += pack('IQQI', 1, 16, 1 << 30, 1) + bytes(15 * 12)
    data += pack('IIQ', 125, 1000059000, 0) + bytes(55 * 4)
    data += pack('IQIQ7I', 124, 1, 1000059005, 0, 7, 1, 64, 1, 1, 1, 0)
    return data


def _extensions(names):
    if not names:
        return pack('IQ', 0, 0)
    data = pack('IQQ', len(names), PTR, len(names))
    for name in names:
        raw = name.encode('ascii')
        # Strings carry their length without the 4-byte alignment padding.
        data += pack('QQ', PTR, len(raw)) + raw + bytes(-len(raw) % 4)
    return data


def setup(instance_extensions=(), device_extensions=()):
    create = pack('IQIQIQ', 1, 0, 0, 0, 0, 0) + _extensions(instance_extensions)
    data = call(0, 'Q', PTR) + create + pack('QQIQ', 0, PTR, 0, INSTANCE)
    data += physical_device()
    data += call(2, 'QQQIIQQ', INSTANCE, PTR, PTR, 0, 1, 1, PHYSICAL)
    data += call(11, 'QQIQIIQQ', PHYSICAL, PTR, 3, 0, 0, 1, PTR, 1)
    data += pack('IQIIIQQf', 2, 0, 0, 0, 1, PTR, 1, 1.)
    data += pack('IQ', 0, 0) + _extensions(device_extensions)
    data += pack('QQQIQ', 0, 0, PTR, 0, DEVICE)
    data += call(17, 'QIIQQ', DEVICE, 0, 0, PTR, QUEUE)
    data += call(85, 'QQIQIIQQIQ', DEVICE, PTR, 39, 0, 0, 0, 0, PTR, 0, POOL)
    return data


def buffer_records(device, handle, size, usage=3):
    memory = handle + 1
    data = call(0x20000032, 'QQIQIQIIIQ', device, PTR, 12, 0, 0, size, usage, 0, 0, 0)
    yield data + pack('QQIQQ', 0, PTR, 0, handle, 0)
    yield call(0x20002, 'QQIIQQQII', device, handle, 127, 1000146003, 0, size, 64, 1, 0)
    yield call(0x20000015, 'QQIQQIQQIQQ', device, PTR, 5, 0, size, 0, 0, PTR, 0, memory, 0)
    yield call(29, 'QQQQI', device, handle, memory, 0, 0)


def buffer(handle, size, usage=3):
    return b''.join(buffer_records(DEVICE, handle, size, usage))


def submit(cmd, batch, handles):
    data = bytearray(call(88, 'QQIQQIIQIQQ', DEVICE, PTR, 40, 0, POOL, 0, 1, PTR, 0, 1, cmd))
    data += call(90, 'QQIQIQI', cmd, PTR, 42, 0, 0, 0, 0)
    for op, *args in batch:
        if op == 'host':
            continue
        dst = handles[args[0]]
        if op == 'fill':
            data += call(118, 'QQQQI', cmd, dst, *args[1:])
        elif op == 'update':
            _, offset, count, payload = args
            data += call(117, 'QQQQQQ', cmd, dst, offset, count, PTR, count) + payload
        elif op == 'copy':
            src = dst
            data += call(112, 'QQQIQQQQQ', cmd, src, handles[args[1]], 1, PTR, 1, *args[2:])
        else:
            raise ValueError(f'unsupported operation {op}')
        # Complete transfer reads/writes before the next transfer or host access.
        data += call(126, 'QIIIIQQIQIIIQIQ', cmd, 4096, 0x5000, 0, 1, PTR, 1,
                     46, 0, 0x1800, 0x3800, 0, 0, 0, 0)
    data += call(91, 'QI', cmd, 0)
    data += call(18, 'QIQQIQIQQIQQQIQQI', QUEUE, 1, PTR, 1, 4, 0, 0, 0, 0, 1,
                 PTR, 1, cmd, 0, 0, 0, 0)
    data += call(19, 'QI', QUEUE, 0)
    return data


def encode(sizes, batches):
    code = bytearray(setup())
    handles = {}
    for i, (key, size) in enumerate(sizes.items()):
        handles[key] = 0x100000 + 2*i
        code += buffer(handles[key], size)
    for i, batch in enumerate(batches):
        # Odd-size initialization cannot be expressed by vkCmdUpdateBuffer.
        # Host writes occur before the command buffer is submitted.
        for op, *args in batch:
            if op != 'host':
                continue
            key, offset, count, payload = args
            memory = handles[key] + 1
            address = 0x100000000
            code += call(23, 'QQQQIQIQ', DEVICE, memory, 0, sizes[key], 0, PTR, 0, address)
            code += call(0x20003, 'QQQ', address, offset, count)
            code += payload + bytes(-count % 4)
            code += call(24, 'QQ', DEVICE, memory)
        code += submit(0x200000 + i, batch, handles)
    code += call(86, 'QQQ', DEVICE, POOL, 0)
    for handle in handles.values():
        code += call(51, 'QQQ', DEVICE, handle, 0)
        code += call(22, 'QQQ', DEVICE, handle + 1, 0)
    code += call(12, 'QQ', DEVICE, 0) + call(1, 'QQ', INSTANCE, 0)
    return metadata() + pack('I', len(code)) + code


def write(path, sizes, batches):
    payload = encode(sizes, batches)
    with ZipFile(path, 'w', ZIP_DEFLATED) as z:
        z.writestr('0.calls.pvrcbn.part', payload)
