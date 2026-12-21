"""Dispatch HD offscreen Vulkan trims and extract In Vitro 2 frames.

Each shot owns a command pool and three pre-recorded command buffers for BLAS,
TLAS and rendering. Keep the selected shot's setup and destruction. Materialize
its latest host writes, then submit the three buffers once. Output is the
coherent RGBA8 storage buffer after the last compute dispatch.
"""

from hashlib import sha256
from struct import pack

import benchmark_stream
import capture_zip
import full_stream
import ray_stream
import trim_regions
from reader import WHOLE, u32, u64, unpack
from snapshot_vk import OPCODES

_SIZE = benchmark_stream.HD_RGBA8_BYTES
_NAMES = {op: name for name, op in OPCODES.items()}
_NAMES.update(trim_regions._INTERNAL)
_WAIT = "vkQueueWaitIdle"
_WRITE = "mapped_write"
_SUBMITS = ("vkQueueSubmit", "vkDeviceWaitIdle") * 2 + ("vkQueueSubmit", _WAIT)

# Extra packet layouts in the In Vitro variant of the Linux 0.17 RT stream.
_FIXED = {
    "vkCreateDescriptorSetLayout": 252, "vkUpdateDescriptorSets": 696,
    "vkCreateImage": 124, "image_requirements": 60, "vkGetImageMemoryRequirements": 48,
    "vkBindImageMemory": 40, "vkCreateImageView": 116, "vkCreateRenderPass": 308,
    "vkCreateFramebuffer": 120, "vkCreateGraphicsPipelines": 848, "vkCreateComputePipelines": 168,
    "vkCmdPushConstants": 68, "vkCmdBeginRenderPass": 120, "vkCmdBindVertexBuffers": 68,
    "vkCmdDraw": 28, "vkCmdEndRenderPass": 12, "vkCmdCopyImageToBuffer": 108, "vkCmdDispatch": 24,
    "vkDestroyFramebuffer": 28, "vkDestroyRenderPass": 28, "vkDestroyImageView": 28,
    "vkDestroyImage": 28,
}


def _require(ok, reason):
    if not ok:
        raise ValueError(f"unsupported In Vitro capture: {reason}")


def matches(source, prepared):
    import aster_trim

    if aster_trim.matches_device(prepared):
        return aster_trim.matches_source(source)
    with prepared[0].open("rb") as f:
        f.seek(20)
        d = f.read(396)
    # Helios requests these same three extensions in a different order.
    return (len(d) == 396 and u32(d, 0) == OPCODES["vkCreateDevice"]
            and u32(d, 200) == u64(d, 212) == 3
            and d[236:265] == b"VK_KHR_acceleration_structure"
            and d[284:311] == b"VK_KHR_ray_tracing_pipeline"
            and d[328:359] == b"VK_KHR_deferred_host_operations"
            and ray_stream._header(source)[2])


def _prefix(code):
    raw, device = full_stream._initialization(code)
    manifest = full_stream._manifest_end(code)
    instance, physical = unpack(raw, 0, "QQ")
    pos = code.find(pack("<IQ", OPCODES["vkEnumeratePhysicalDevices"], instance), manifest, device)
    _require(manifest and pos > 0, "physical device manifest")
    names = ["instance_manifest", "vkCreateInstance", "physical_device_manifest"]
    for name, length in (
        ("vkEnumeratePhysicalDevices", 36), ("vkEnumeratePhysicalDevices", 52),
        ("vkGetPhysicalDeviceFeatures2", 340), ("vkGetPhysicalDeviceQueueFamilyProperties", 32),
        ("vkGetPhysicalDeviceQueueFamilyProperties", 64), ("vkGetPhysicalDeviceProperties2", 1548),
        ("vkGetPhysicalDeviceMemoryProperties", 492), ("vkEnumerateDeviceExtensionProperties", 44),
        ("vkEnumerateDeviceExtensionProperties", 0),
    ):
        token = instance if name == "vkEnumeratePhysicalDevices" else physical
        _require(unpack(code, pos, "IQ") == (OPCODES[name], token), name)
        if not length:
            count = u64(code, pos + 44)
            _require(count == u32(code, pos + 40) <= 4096, "extension count")
            length = 52 + count * 268
        names.append(name)
        pos += length
    _require(pos == device, "pre-device queries")
    return names, pos


def _length(code, pos, name, external):
    if name in _FIXED or name == "vkAllocateMemory":
        _require(not external, "unexpected external data")
        if name == "vkAllocateMemory":
            return 100 if u64(code, pos + 24) else 80
        return _FIXED[name]
    return ray_stream._size(code, pos, name, external)


def _group_table(first, selected, shot, sbt):
    # Lavapipe assigns three sequential 32-byte group handles to each new
    # pipeline. After dropping earlier shots this becomes the first pipeline.
    # Rebase the expected result and its SBT copy together. The player still
    # compares all 96 bytes with the actual driver response.
    for query in (first, selected):
        _require(unpack(query, 20, "IIQ") == (0, 3, 96) and unpack(query, 44, "IQ") == (0, 96),
                 "shader group query")
    _require(sbt[:96] == selected[56:], "shader group table")
    if shot:
        origin = u32(first, 56)
        for query, n in ((first, 0), (selected, shot)):
            expected = b"".join(pack("<I28x", origin + 3 * n + k) for k in range(3))
            _require(query[56:] == expected, "unknown shader group encoding")
    return first[56:]


class Stream:
    def __init__(self, source):
        self.header, self.thread, waits = ray_stream._header(source)
        _require(waits, "expected vkQueueWaitIdle delimiter")
        threads, self.external = full_stream._read(source)
        _require(len(threads) == 1, "expected one thread")
        self.code = code = threads[0]
        self.names, pos = _prefix(code)
        names = self.names
        self.offsets = [None] * len(names)
        while pos < len(code):
            _require(len(names) < 500000, "too many records")
            name = _NAMES.get(u32(code, pos))
            self.offsets.append(pos)
            pos += _length(code, pos, name, len(names) in self.external)
            names.append(name)
        self.offsets.append(pos)
        _require(pos == len(code) and tuple(names[-2:]) == ("vkDestroyDevice", "vkDestroyInstance"),
                 "incomplete stream")
        self.pools = [i for i, name in enumerate(names) if name == "vkCreateCommandPool"]
        self.stops = [i for i, name in enumerate(names) if name == _WAIT]
        _require(1 <= len(self.pools) <= len(self.stops) <= 1000
                 and names[self.pools[0] - 2:self.pools[0]] == ["vkCreateDevice", "vkGetDeviceQueue"]
                 and names.count("vkGetDeviceQueue") == names.count("vkCreateDevice") == 1
                 and self.pools[0] < self.stops[0] and self.pools[-1] < self.stops[-1], "shot boundaries")
        _require(all(self.pools[0] < uid < self.stops[-1] for uid in self.external), "attachment UID")

    def packet(self, uid):
        return memoryview(self.code)[self.offsets[uid]:self.offsets[uid+1]]

    def _restore(self, start, first, stop):
        # The host updates one 256-byte uniform, a 64-byte instance, the
        # 128-byte SBT and an externally stored geometry allocation. Dynamic
        # scenes write subranges of the geometry from subsequent frames.
        maps, writes = {}, {}
        command_buffers, submitted = [], []
        queue = u64(self.packet(self.pools[0] - 1), 28)
        for uid in range(start, stop + 1):
            name, packet = self.names[uid], self.packet(uid)
            if name == "vkMapMemory":
                ptr, size = u64(packet, 52), u64(packet, 28)
                _require(ptr and ptr not in maps and 0 < size <= 128 << 20, "memory mapping")
                maps[ptr] = size
            elif name == "vkBeginCommandBuffer":
                command_buffers.append(u64(packet, 4))
            elif name == _WRITE:
                ptr, offset, size = unpack(packet, 4, "QQQ")
                data = self.external[uid][4:] if size == WHOLE else packet[28:28 + size]
                _require(ptr in maps and offset + len(data) <= maps[ptr] and maps[ptr] != _SIZE
                         and (uid in self.external) == (maps[ptr] > 256),
                         "invalid host write or overwrite of output")
                if ptr not in writes:
                    _require(offset == 0 and len(data) == maps[ptr], "missing initial write")
                    writes[ptr] = (uid, bytearray(data))
                else:
                    _require(maps[ptr] >= 256, "unexpected instance or SBT update")
                    writes[ptr][1][offset:offset + len(data)] = data
            elif name == "vkQueueSubmit":
                _require(u64(packet, 4) == queue and u64(packet, 84) in command_buffers,
                         "unexpected submission")
                submitted.append(u64(packet, 84))
            elif name == _WAIT:
                _require(u64(packet, 4) == queue and not u32(packet, 12), "queue wait")
                _require(submitted == command_buffers or (uid != first and submitted == command_buffers[-1:]),
                         "expected BLAS, TLAS and render submissions")
                submitted.clear()
            elif name == "vkCmdTraceRaysKHR":
                _require(unpack(packet, 140, "III") == (640, 360, 1), "ray launch extent")
            elif name == "vkCmdCopyImageToBuffer":
                _require(unpack(packet, 96, "III") == (1920, 1080, 1), "color extent")
        _require(len(command_buffers) == 3 and len(writes) == 4 and len(maps) == 5
                 and list(maps.values()).count(_SIZE) == 1, "shot resources")
        restored = {len(data): (uid, data) for uid, data in writes.values()}
        _require({64, 128, 256} < restored.keys() and len(restored) == 4, "host input sizes")
        return restored

    def write(self, frame, output):
        _require(0 <= frame < len(self.stops), "frame out of range")
        names = self.names
        stop = self.stops[frame]
        start = max(i for i in self.pools if i < stop)
        end = next((i for i in self.pools if i > stop), len(names) - 2)
        stops = [i for i in self.stops if start < i < end]
        first, last = stops[0], stops[-1]
        setup = names.index(_WRITE, start, first)
        _require(all(names[start:setup].count(name) == count for name, count in (
                    ("vkCmdTraceRaysKHR", 1), ("vkCmdDraw", 1), ("vkCmdDispatch", 2),
                    ("vkCmdCopyImageToBuffer", 1), ("vkQueueSubmit", 0)))
                 and tuple(names[setup:first+1]) == (_WRITE,) * 4 + _SUBMITS
                 and all(tuple(names[a+1:b+1]) in ((_WRITE,) * 2 + _SUBMITS, (_WRITE,) + _SUBMITS[-2:])
                         for a, b in zip(stops, stops[1:]))
                 and all(n.startswith(("vkDestroy", "vkFree", "vkUnmap"))
                         for n in names[last+1:end]), "shot layout")
        restored = self._restore(start, first, stop)
        keep = list(range(self.pools[0])) + list(range(start, setup))
        queries = [i for i in range(start, setup) if names[i] == "vkGetRayTracingShaderGroupHandlesKHR"]
        _require(len(queries) == 1, "shader group count")
        query = queries[0]
        sbt, table = restored[128]
        handles = _group_table(self.packet(names.index("vkGetRayTracingShaderGroupHandlesKHR")),
                               self.packet(query), self.pools.index(start), table)
        for size in (128, 64):
            keep.append(restored[size][0])
        uid, geometry = restored[max(restored)]
        _require(uid in self.external, "expected external geometry")
        external_uid = len(keep)
        keep.append(uid)
        roi = len(keep)
        camera, uniform = restored[256]
        keep.append(camera)
        keep.extend(range(first - 5, first + 1))
        keep.extend(range(last + 1, end))
        keep.extend(range(len(names) - 2, len(names)))
        # Restore all mapped inputs before the first submission. The two
        # acceleration structures must be built even for a static later frame.
        code = [self.code[:self.offsets[self.pools[0]]]]
        for i in keep[self.pools[0]:]:
            p = self.packet(i)
            if i == query:
                code.extend([p[:56], handles])
            elif i == sbt:
                code.extend([p[:28], handles, table[96:]])
            elif i == camera:
                code.extend([p[:28], uniform])
            else:
                code.append(p)
        length = sum(map(len, code))
        data = [full_stream._DATA_HEADER, self.thread, pack("<II", external_uid, len(geometry)), geometry]
        capture_zip.write(output, [
            ("0.calls.pvrcbn.part", len(self.header) + 4 + length, [self.header, pack("<I", length), *code]),
            ("0.data.pvrcbn.part", sum(map(len, data)), data),
        ])
        return [names[i] for i in keep], roi, stop


def trim(args, prepared, work, output):
    import aster_trim

    if aster_trim.matches_device(prepared):
        return aster_trim.trim(args, prepared, work, output)
    frame = args.span[0]
    stream = Stream(args.input)
    names, roi, stop = stream.write(frame, output)
    first = stream.stops[frame-1] + 1 if frame else stream.pools[0]
    ordinal = sum(i < stop for i in stream.pools)
    return verify(args, prepared, work, output, names, roi, first, stop, len(stream.stops), ordinal,
                  "In Vitro", "after restoring In Vitro geometry")


def verify(args, prepared, work, output, names, roi, first, stop, total, ordinal, profile, basis):
    from trim import ROOT, command, env_for

    frame = args.span[0]
    ref = args.reference_raw
    if ref is None:
        ref = work / "source.rgba"
        env = benchmark_stream.observe(env_for(None), ref, _SIZE, ordinal, skip_waits=frame, wait_stride=total)
        command([ROOT / "native/mtk-full", *prepared, "--offscreen"], work, env, args.timeout)
    actual = work / "trim.rgba"
    env = benchmark_stream.observe(env_for(None), actual, _SIZE)
    log = command([ROOT / "native/mtk-full", *full_stream.prepare(output, work), "--offscreen"], work, env, args.timeout)
    regions = trim_regions.vulkan_index(names, roi, basis, log, offscreen=True)
    regions["source_roi"] = dict(first_uid=first, last_uid=stop)
    if any(not path.is_file() or path.stat().st_size != _SIZE for path in (ref, actual)):
        raise ValueError(f"{profile} frame {frame}: missing or incomplete RGBA8 readback")
    data = actual.read_bytes()
    if data != ref.read_bytes():
        raise ValueError(f"{profile} frame {frame}: RGBA8 readback differs from original")
    digest = sha256(data).hexdigest()
    return dict(backend="MTKCarbon Vulkan offscreen " + profile, source_frames=total,
                width=1920, height=1080, reference="supplied raw" if args.reference_raw else "source replay",
                source_frame_sha256=[digest], frame_sha256=[digest], regions=regions,
                readback=dict(format="RGBA8", width=1920, height=1080, bytes=_SIZE, sha256=digest))
