"""Extract one Aster Basin v3.1 HD offscreen frame.

The main command buffer resets its descriptor pool at the start of each
frame. A second command buffer copies the result to a fresh mapped staging
buffer before vkQueueWaitIdle. The layout checks below apply to the 0.17
Linux trace, including initial texture uploads and shot-local mesh uploads.
"""
from struct import pack

import benchmark_stream
import bundle
import capture_zip
import full_stream
import snl_data
import trim_regions
from reader import WHOLE, blocks, fields, u32, u64, unpack
from snapshot_vk import OPCODES

_NAMES = {op: name for name, op in OPCODES.items()}
_NAMES.update(trim_regions._INTERNAL)
_WRITE = "mapped_write"
_START = "vkResetDescriptorPool"
_END = "vkQueueWaitIdle"
_SIZE = benchmark_stream.HD_RGBA8_BYTES
_BUFFER = ("vkCreateBuffer", "buffer_requirements", "vkGetBufferMemoryRequirements",
           "vkGetPhysicalDeviceMemoryProperties", "vkAllocateMemory", "vkBindBufferMemory", "vkMapMemory")
_COPY = (*_BUFFER, "vkAllocateCommandBuffers", "vkBeginCommandBuffer", "vkCmdPipelineBarrier",
         "vkCmdCopyImageToBuffer", "vkCmdPipelineBarrier", "vkCmdPipelineBarrier",
         "vkEndCommandBuffer", "vkQueueSubmit", _END)
_RETIRE = ("vkFreeCommandBuffers", "vkUnmapMemory", "vkDestroyBuffer", "vkFreeMemory")
_STATE = {"vkCreateComputePipelines", "vkCreateGraphicsPipelines", "vkCreateSampler"}
# A later shot also creates a texture and its shader layouts while recording.
# Preserve the matching resource lifetimes even when skipping that shot.
_EXTRA = {*_BUFFER, *_RETIRE, "vkAllocateCommandBuffers", "vkCreateShaderModule",
          "vkCreateDescriptorSetLayout", "vkCreatePipelineLayout", "vkGetPhysicalDeviceImageFormatProperties",
          "vkCreateImage", "image_requirements", "vkGetImageMemoryRequirements", "vkBindImageMemory",
          "vkCreateImageView"}


def _require(ok, why):
    if not ok:
        raise ValueError(f"unsupported Aster Basin capture: {why}")


def _device(code, pos):
    return (pos + 756 <= len(code) and u32(code, pos) == OPCODES["vkCreateDevice"]
            and (u32(code, pos + 32), u32(code, pos + 44)) == (53, 51)
            and u32(code, pos + 652) == OPCODES["vkGetDeviceQueue"]
            and u32(code, pos + 688) == OPCODES["vkCreateCommandPool"]
            and u32(code, pos + 720) & 2)


def matches_device(prepared):
    with prepared[0].open("rb") as calls:
        return bool(_device(calls.read(776), 20))


def _header(part):
    meta, spans = blocks(part)
    header = part[:spans[0][0] - 4]
    info = fields(header[16:])
    options = fields(fields(info.get(3, b"")).get(1, b""))
    valid = meta["process"] == "python" and options.get(8) == pack("<I", 64)
    return header, fields(info.get(6, b"")).get(1), valid


def matches_source(source):
    _, part = next(bundle.read_parts(source, max_calls=512 << 20))
    if not _header(part)[2]:
        return False
    _, code = full_stream._calls(part, True)
    _, pos = full_stream._initialization(code)
    return bool(_device(code, pos))


def _prefix(code):
    raw, device = full_stream._initialization(code)
    _require(_device(code, device), "device feature chain")
    manifest = full_stream._manifest_end(code)
    enum = pack("<IQ", OPCODES["vkEnumeratePhysicalDevices"], u64(raw, 0))
    pos = code.find(enum, manifest, device)
    _require(manifest and pos > 0, "device manifest")
    names = ["instance_manifest", "vkCreateInstance", "physical_device_manifest"]
    while pos < device:
        op = u32(code, pos)
        name = _NAMES.get(op, "")
        _require(name.startswith(("vkEnumerate", "vkGetPhysicalDevice")), "device query")
        step = snl_data._step(op ^ 0x04000000, code, pos)
        _require(step and len(names) < 100, "device query layout")
        names.append(name)
        pos += step
    _require(pos == device, "device boundary")
    return names, pos


def _length(code, pos, name, external):
    if name == _WRITE:
        size = u64(code, pos + 20)
        _require(external == (size == WHOLE), "external upload UID")
        return 28 if external else 28 + ((size + 3) & ~3)
    _require(not external, "unexpected external data")
    # The last shot binds depth as well as one color attachment.
    if name == "vkCmdBeginRendering" and u32(code, pos + 60) == 1 and u64(code, pos + 144):
        return 224
    if name == "vkCreateGraphicsPipelines" and u32(code, pos + 68) == 1 and u32(code, pos + 92):
        return 916
    length = snl_data._step(u32(code, pos) ^ 0x04000000, code, pos)
    _require(length and name, f"packet at {pos}")
    return length


class Stream:
    def __init__(self, source):
        self.header, self.thread, waits = _header(next(bundle.read_parts(source, max_calls=512 << 20))[1])
        _require(waits, "expected queue wait delimiter")
        threads, self.external = full_stream._read(source)
        _require(len(threads) == 1, "expected one thread")
        self.code = code = threads[0]
        self.names, pos = _prefix(code)
        names = self.names
        self.device = len(names)
        self.offsets = [None] * self.device
        while pos < len(code):
            _require(len(names) - self.device < 500000, "too many records")
            name = _NAMES.get(u32(code, pos))
            self.offsets.append(pos)
            pos += _length(code, pos, name, len(names) in self.external)
            names.append(name)
        self.offsets.append(pos)
        _require(pos == len(code) and names[-1] == "vkDestroyInstance"
                 and names.count("vkGetDeviceQueue") == names.count("vkCreateCommandPool") == 1
                 and all(self.device <= uid < len(names) for uid in self.external), "stream boundaries")
        self.starts = [i for i, n in enumerate(names) if n == _START]
        self.stops = [i for i, n in enumerate(names) if n == _END]
        _require(0 < len(self.starts) == len(self.stops) <= 1000, "frame delimiters")
        queue = u64(self.packet(names.index("vkGetDeviceQueue")), 28)
        for a, b, nxt in zip(self.starts, self.stops, self.starts[1:] + [len(names)]):
            _require(a < b - 15 and b + 4 < nxt
                     and tuple(names[b-15:b+1]) == _COPY and tuple(names[b+1:b+5]) == _RETIRE
                     and u64(self.packet(b - 15), 36) == _SIZE
                     and u64(self.packet(b - 15), 84) == u64(self.packet(b - 5), 24)
                     and unpack(self.packet(b - 5), 96, "III") == (1920, 1080, 1)
                     and unpack(self.packet(b), 4, "QI") == (queue, 0), "frame copy")

    def packet(self, uid):
        return memoryview(self.code)[self.offsets[uid]:self.offsets[uid+1]]

    def _live_writes(self, first):
        # Tracking the mapping lifetime matters: later shots reuse the same
        # host address for a different allocation. Keep updates to live meshes.
        memory, writes = {}, {}
        for uid in range(self.device, first):
            name = self.names[uid]
            if name == "vkMapMemory":
                p = self.packet(uid)
                key, ptr = u64(p, 12), u64(p, 52)
                _require(key not in memory and ptr not in writes, "ambiguous mapping")
                memory[key] = ptr
                writes[ptr] = []
            elif name == "vkUnmapMemory":
                ptr = memory.pop(u64(self.packet(uid), 12), None)
                _require(ptr in writes, "missing mapping")
                del writes[ptr]
            elif name == _WRITE:
                ptr, offset, size = unpack(self.packet(uid), 4, "QQQ")
                _require(ptr in writes, "missing host update target")
                if size == WHOLE:
                    size = len(self.external[uid]) - 4
                updates = writes[ptr]
                while updates and offset <= updates[-1][1] and offset + size >= updates[-1][2]:
                    updates.pop()
                updates.append((uid, offset, offset + size))
        return {uid for updates in writes.values() for uid, _, _ in updates}

    def select(self, frame):
        _require(0 <= frame < len(self.stops), "frame out of range")
        first, last = self.starts[frame], self.stops[frame]
        live = self._live_writes(first)
        names = self.names
        keep = list(range(self.starts[0]))
        roi = None
        for start, stop, nxt in zip(self.starts, self.stops, self.starts[1:] + [len(names)]):
            commands = range(start, stop - 15)
            if start == first:
                _require(names[start:stop].count("vkQueueSubmit") == 2
                         and not any(names[i] in _EXTRA for i in commands), "nested upload in frame")
                # Allocate the destination and its copy command buffer once.
                # The pool supports implicit reset on vkBeginCommandBuffer.
                keep.extend(i for i in commands if names[i] in _STATE)
                keep.extend(range(stop - 15, stop - 7))
                roi = len(keep)
                keep.extend(i for i in commands if names[i] not in _STATE)
                keep.extend(range(stop - 7, nxt))
            else:
                keep.extend(i for i in commands if names[i] in _STATE or names[i] in _EXTRA or i in live)
                keep.extend(range(stop + 5, nxt))
        return keep, roi, first, last

    def write(self, frame, output):
        keep, roi, first, last = self.select(frame)
        code = [self.code[:self.offsets[self.device]]]
        data = [full_stream._DATA_HEADER, self.thread]
        for new, old in enumerate(keep[self.device:], self.device):
            code.append(self.packet(old))
            if old in self.external:
                data.extend([pack("<I", new), self.external[old]])
                _require(len(data[-1]) % 4 == 0, "unaligned upload")
        length = sum(map(len, code))
        capture_zip.write(output, [
            ("0.calls.pvrcbn.part", len(self.header) + 4 + length, [self.header, pack("<I", length), *code]),
            ("0.data.pvrcbn.part", sum(map(len, data)), data),
        ])
        return [self.names[i] for i in keep], roi, first, last


def trim(args, prepared, work, output):
    from offscreen_trim import verify

    frame = args.span[0]
    stream = Stream(args.input)
    total = len(stream.stops)
    names, roi, first, last = stream.write(frame, output)
    del stream
    return verify(args, prepared, work, output, names, roi, first, last, total, frame + 1,
                  "Aster Basin", "after restoring Aster Basin buffers")
