"""Lossless single-frame extraction for the Carbon 0.17 Helios V4 RT profile.

One thread, one queue and one command buffer. The output is two consecutive
RGBA32F planes in a coherent mapped buffer. Each vkQueueWaitIdle ends a frame.
All object handles and Vulkan device addresses stay trace-local.
"""

from pathlib import Path
from struct import pack

import capture_zip
import full_stream
import trim_regions
from bundle import read_parts
from reader import blocks, fields, unpack, u32, u64
from snapshot_vk import OPCODES

_NAMES = {op: name for name, op in OPCODES.items()}
_NAMES.update(trim_regions._INTERNAL)
_WAIT = 'vkQueueWaitIdle'
_TRACE = 'vkCmdTraceRaysKHR'
_BUILD = 'vkCmdBuildAccelerationStructuresKHR'
_WRITE = 'mapped_write'
_PLANE_SIZE = 1920 * 1080 * 16
_UPDATE = ('vkGetAccelerationStructureBuildSizesKHR', 'vkResetCommandPool', 'vkBeginCommandBuffer',
           _BUILD, 'vkCmdPipelineBarrier', 'vkEndCommandBuffer', _WRITE, 'vkQueueSubmit',
           'vkDeviceWaitIdle')
_RENDER = ('vkResetCommandPool', 'vkBeginCommandBuffer', 'vkCmdPipelineBarrier',
           'vkCmdBindPipeline', 'vkCmdBindDescriptorSets', 'vkCmdPushConstants', _TRACE,
           'vkCmdPipelineBarrier', 'vkCmdCopyBuffer', 'vkCmdCopyBuffer', 'vkCmdPipelineBarrier',
           'vkEndCommandBuffer')
_END = ('vkQueueSubmit', _WAIT)
_EXTENSIONS = (b'VK_KHR_ray_tracing_pipeline', b'VK_KHR_acceleration_structure',
               b'VK_KHR_deferred_host_operations')

# Linux x86-64, 0.17, one queue, one command buffer per submit and no semaphores.
# Reject other shapes at their packet boundary instead of resynchronizing on a
# matching word inside an opaque shader, push constants or mapped memory.
_FIXED = {
    'vkCreateDevice': 396, 'vkGetDeviceQueue': 36, 'vkCreateCommandPool': 68,
    'vkAllocateCommandBuffers': 76, 'vkCreateBuffer': 100, 'buffer_requirements': 60,
    'vkGetBufferMemoryRequirements': 48, 'vkAllocateMemory': 100, 'vkBindBufferMemory': 40,
    'vkGetBufferDeviceAddress': 48, 'vkMapMemory': 60, 'vkResetCommandPool': 28,
    'vkBeginCommandBuffer': 48, 'vkCmdCopyBuffer': 72, 'vkCmdPipelineBarrier': 88,
    'vkEndCommandBuffer': 16, 'vkQueueSubmit': 116, 'vkDeviceWaitIdle': 16,
    'vkUnmapMemory': 20, 'vkDestroyBuffer': 28, 'vkFreeMemory': 28,
    'vkCreateAccelerationStructureKHR': 108, 'vkGetAccelerationStructureDeviceAddressKHR': 48,
    'vkCreateDescriptorSetLayout': 228, 'vkCreateDescriptorPool': 104,
    'vkAllocateDescriptorSets': 96, 'vkUpdateDescriptorSets': 604, 'vkCreatePipelineLayout': 124,
    'vkCreateRayTracingPipelinesKHR': 484, 'vkGetRayTracingShaderGroupHandlesKHR': 152,
    'vkCmdBindPipeline': 24, 'vkCmdBindDescriptorSets': 68, 'vkCmdPushConstants': 128,
    _TRACE: 152, _WAIT: 16, 'vkDestroyCommandPool': 28, 'vkDestroyPipeline': 28,
    'vkDestroyPipelineLayout': 28, 'vkDestroyDescriptorPool': 28,
    'vkDestroyDescriptorSetLayout': 28, 'vkDestroyShaderModule': 28,
    'vkDestroyAccelerationStructureKHR': 28, 'vkDestroyDevice': 20, 'vkDestroyInstance': 20,
}


def require(ok, reason):
    if not ok:
        raise ValueError(f'unsupported offscreen RT stream: {reason}')


def _header(source):
    _, part = next(read_parts(source))
    _, spans = blocks(part)
    header = part[:spans[0][0] - 4]
    info = fields(header[16:])
    options = fields(fields(info.get(3, b'')).get(1, b''))
    return header, fields(info.get(6, b'')).get(1), options.get(8) == pack('<I', 64)


def _ray_device(packet):
    # VkDeviceCreateInfo with the RT pipeline, acceleration structure and
    # buffer device address feature chain, followed by the enabled extensions.
    if (len(packet) != _FIXED['vkCreateDevice'] or u32(packet, 0) != OPCODES['vkCreateDevice']
            or tuple(u32(packet, p) for p in (20, 32, 44, 56)) != (3, 1000347000, 1000150013, 1000257000)
            or not all(u64(packet, p) for p in (24, 36, 48))
            or not all(u32(packet, p) == 1 for p in (68, 80, 100))
            or u64(packet, 60) or u32(packet, 200) != 3 or u64(packet, 212) != 3):
        return False
    pos = 220
    for extension in _EXTENSIONS:
        if (not u64(packet, pos) or u64(packet, pos + 8) != len(extension)
                or packet[pos + 16:pos + 16 + len(extension)] != extension):
            return False
        pos += 16 + ((len(extension) + 3) & ~3)
    return True


def matches(source: Path, prepared) -> bool:
    """Probe the prepared device before reopening the original for its frame delimiter."""
    with prepared[0].open('rb') as calls:
        calls.seek(20)  # full_stream's <instance, physicalDevice, apiVersion>
        if not _ray_device(calls.read(_FIXED['vkCreateDevice'])):
            return False
    return _header(source)[2]


def _prefix(code):
    raw, device = full_stream._initialization(code)
    instance, physical, _ = unpack(raw, 0, 'QQI')
    manifest = full_stream._manifest_end(code)
    require(manifest, 'missing instance manifest')
    require(_ray_device(code[device:device + _FIXED['vkCreateDevice']]), 'device features')
    names = ['instance_manifest', 'vkCreateInstance', 'physical_device_manifest']
    start = code.find(pack('<IQ', OPCODES['vkEnumeratePhysicalDevices'], instance), manifest, device)
    require(start > 0, 'missing physical device enumeration')
    # Count the API calls omitted from native replay, including count-only queries.
    for name, size in (
        ('vkEnumeratePhysicalDevices', 36), ('vkEnumeratePhysicalDevices', 52),
        ('vkGetPhysicalDeviceProperties', 888), ('vkEnumerateDeviceExtensionProperties', 44),
        ('vkEnumerateDeviceExtensionProperties', 0), ('vkGetPhysicalDeviceFeatures2', 340),
        ('vkGetPhysicalDeviceQueueFamilyProperties', 32),
        ('vkGetPhysicalDeviceQueueFamilyProperties', 64), ('vkGetPhysicalDeviceProperties2', 1548),
        ('vkGetPhysicalDeviceMemoryProperties', 492), ('vkEnumerateDeviceExtensionProperties', 44),
        ('vkEnumerateDeviceExtensionProperties', 0),
    ):
        token = instance if name == 'vkEnumeratePhysicalDevices' else physical
        require(unpack(code, start, 'IQ') == (OPCODES[name], token), name)
        if not size:
            count = u64(code, start + 44)
            require(count == u32(code, start + 40) <= 4096, 'device extension count')
            size = 52 + count * 268
        names.append(name)
        start += size
    require(start == device, 'unexpected pre-device queries')
    return names, device


def _size(code, start, name, external):
    if name == _WRITE:
        n = u64(code, start + 20)
        require(external == (n == (1 << 64) - 1), 'external attachment UID')
        return 28 if external else 28 + ((n + 3) & ~3)
    require(not external, 'unexpected external attachment')
    if name == 'vkCreateShaderModule':
        size = u64(code, start + 36)
        require(0 < size == u64(code, start + 52) * 4, 'shader word count')
        return 88 + size
    if name in (_BUILD, 'vkGetAccelerationStructureBuildSizesKHR'):
        # One geometry per build. Triangles in BLAS, instances in TLAS.
        base = start + (32 if name == _BUILD else 24)
        kind = u32(code, base + 12)
        require(kind in (0, 1) and u32(code, base + 40) == u64(code, base + 52) == 1
                and u32(code, base + 72) == (0 if kind else 2), 'geometry type or count')
        return (200 if name == _BUILD else 208) + kind * 32
    require(name in _FIXED, f'packet at offset {start}')
    if name == 'vkAllocateCommandBuffers':
        require(u32(code, start + 44) == u64(code, start + 60) == 1, 'command buffer count')
    elif name == 'vkCmdPushConstants':
        require(u32(code, start + 28) == u64(code, start + 40) == 80, 'push constant size')
    elif name == 'vkQueueSubmit':
        require(u32(code, start + 12) == u64(code, start + 24) == 1
                and u32(code, start + 64) == u64(code, start + 76) == 1
                and not (u32(code, start + 44) or u32(code, start + 92)), 'queue submit')
    elif name == 'vkCmdPipelineBarrier':
        require(u32(code, start + 24) == u64(code, start + 36) == 1
                and not (u32(code, start + 64) or u32(code, start + 76)), 'barrier counts')
    elif name == 'vkCmdCopyBuffer':
        require(u32(code, start + 28) == u64(code, start + 40) == 1, 'copy region count')
    return _FIXED[name]


class Stream:
    def __init__(self, source, *, allow_single=False):
        self.header, self.thread, waits = _header(source)
        require(waits, 'expected only vkQueueWaitIdle as delimiter')
        threads, self.records = full_stream._read(source)
        require(len(threads) == 1, 'multiple threads')
        self.code = code = threads[0]
        names, pos = _prefix(code)
        self.names = names
        self.device = len(names)
        self.offsets = [None] * self.device
        while pos < len(code):
            uid = len(names)
            require(uid < 500000, 'record limit')
            name = _NAMES.get(u32(code, pos))
            length = _size(code, pos, name, uid in self.records)
            self.offsets.append(pos)
            names.append(name)
            pos += length
        self.offsets.append(pos)
        require(pos == len(code) and names[-1] == 'vkDestroyInstance', 'incomplete trace')
        stops = [i + 1 for i, name in enumerate(names) if name == _WAIT]
        require((1 if allow_single else 2) <= len(stops) <= 1000
                and names.count(_TRACE) == len(stops), 'frame delimiters')
        # A trimmed nonzero frame keeps the SBT upload before its TLAS update.
        self.starts_with_update = len(stops) == 1 and names[stops[0] - 3] != _WRITE
        first = (_UPDATE + _RENDER if self.starts_with_update else _RENDER + (_WRITE,)) + _END
        self.start = stops[0] - len(first)
        require(self.start >= self.device and tuple(names[self.start:stops[0]]) == first,
                'initial render')
        require(all(self.device <= i < self.start for i in self.records), 'non-setup external data')
        self.bounds = [self.start, *stops]
        require(self.start > self.device and stops[-1] < len(names)
                and names[:self.start].count('vkGetDeviceQueue') == 1
                and names[:self.start].count('vkAllocateCommandBuffers') == 1
                and names[:self.start].count('vkCreateRayTracingPipelinesKHR') == 1
                and names[stops[-1]] == 'vkDeviceWaitIdle'
                and all(n.startswith(('vkDestroy', 'vkFree', 'vkUnmap'))
                        for n in names[stops[-1] + 1:]), 'setup or teardown')
        self.sbt = self.start - 1 if self.starts_with_update else self.start + len(_RENDER)
        self._validate_frames()

    def packet(self, uid):
        return memoryview(self.code)[self.offsets[uid]:self.offsets[uid + 1]]

    def _validate_frames(self):
        names = self.names
        require(names[self.sbt] == _WRITE, 'missing restored SBT')
        first_launch = names.index(_TRACE, self.start)
        trace = self.packet(first_launch)
        require(unpack(trace, 140, 'III') == (1920, 1080, 1), 'launch dimensions')
        queue = u64(self.packet(names.index('vkGetDeviceQueue')), 28)
        stage = u64(self.packet(first_launch + 2), 20)
        sbt = self.packet(self.sbt)
        require(unpack(sbt, 12, 'QQ') == (0, 128), 'SBT write')
        maps, buffers = {}, {}
        staging = []
        memory = initial = None
        planes = []
        for uid in range(self.device, self.start):
            p = self.packet(uid)
            if names[uid] == 'vkCreateBuffer':
                size, handle = u64(p, 36), u64(p, 84)
                buffers[handle] = size
                if size == 2 * _PLANE_SIZE:
                    staging.append(handle)
            elif names[uid] == 'vkDestroyBuffer':
                buffers.pop(u64(p, 12), None)
            elif names[uid] == 'vkMapMemory':
                maps[u64(p, 12)] = (u64(p, 52), u64(p, 20), u64(p, 28))
            elif names[uid] == 'vkUnmapMemory':
                maps.pop(u64(p, 12), None)
            elif names[uid] == 'vkBindBufferMemory' and u64(p, 12) == stage:
                require(memory is None and u64(p, 28) == 0, 'staging binding')
                memory = u64(p, 20)
            elif names[uid] == _BUILD:
                initial = uid
            elif names[uid] == 'vkUpdateDescriptorSets':
                # The two output SSBOs occupy descriptor bindings 1 and 5.
                require(u32(p, 12) == u64(p, 24) == 6 and not planes, 'descriptor writes')
                for binding, pos in ((1, 132), (5, 500)):
                    require(u32(p, pos + 20) == binding and u32(p, pos + 32) == 7,
                            'output descriptor')
                    planes.append(u64(p, pos + 60))
        # The replay observer selects the first matching allocation by size.
        require(staging == [stage] and buffers.get(stage) == 2 * _PLANE_SIZE,
                'expected a unique staging buffer')
        require(len(set(planes)) == 2 and all(buffers.get(p) == _PLANE_SIZE for p in planes),
                'output buffers')
        require((u64(sbt, 4), 0, 128) in maps.values(), 'SBT mapping')
        pointer, offset, length = maps.get(memory, (None, None, None))
        require(pointer and offset == 0 and length == _PLANE_SIZE * 2, 'staging map')
        require(initial is not None and tuple(names[initial:initial + 6]) == _UPDATE[3:],
                'initial TLAS submission')
        tlas = self.packet(initial)
        require(u32(tlas, 44) == 0 and u32(tlas, 52) == 0, 'initial TLAS')
        instance_header = self.packet(initial + 3)[:28]
        pointer, offset, length = unpack(instance_header, 4, 'QQQ')
        require(offset == 0 and 0 < length == u32(tlas, 184) * 64
                and (pointer, offset, length) in maps.values(), 'initial TLAS instances')
        for f, (a, b) in enumerate(zip(self.bounds, self.bounds[1:])):
            if f or self.starts_with_update:
                require(tuple(names[a:b]) == _UPDATE + _RENDER + _END, f'frame {f} structure')
                update = self.packet(a + 3)
                require(u32(update, 44) == 0 and u32(update, 52) == 1
                        and u64(update, 56) == u64(update, 64) == u64(tlas, 64)
                        and u64(update, 124) == u64(tlas, 124), 'TLAS update')
                instances = self.packet(a + 6)
                require(instances[:28] == instance_header
                        and unpack(instances, 12, 'QQ') == (0, u32(update, 184) * 64),
                        'incomplete TLAS instances')
                a += len(_UPDATE)
            launch = a + _RENDER.index(_TRACE)
            # Camera.samples[0] sits at byte 64 in the 80-byte raygen push.
            # Only a zero start sample makes the two planes independent of
            # the preceding launch's accumulation.
            push = self.packet(launch - 1)
            require(unpack(push, 20, 'III') == (0x100, 0, 80) and u32(push, 48 + 64) == 0,
                    f'frame {f} requires accumulation')
            require(unpack(self.packet(b - 1), 4, 'QI') == (queue, 0)
                    and self.packet(launch) == trace, 'queue or launch change')
            for plane in range(2):
                p = self.packet(launch + plane + 2)
                require(unpack(p, 12, 'QQ') == (planes[plane], stage)
                        and unpack(p, 48, 'QQQ') == (0, plane * _PLANE_SIZE, _PLANE_SIZE),
                        'expected two RGBA32F plane copies')

    def reference(self, frame, prepared, work):
        """Replay every original packet through the selected wait, then teardown.

        The single-threaded stream has no external writes outside setup, so the
        prepared data file remains valid. Never modify the original recording.
        """
        require(0 <= frame < len(self.bounds) - 1, 'frame out of range')
        calls, data = prepared
        result = work / 'reference.calls'
        with calls.open('rb') as src, result.open('xb') as dst:
            dst.write(src.read(20))  # native instance / physical device / version
            code = memoryview(self.code)
            dst.write(code[self.offsets[self.device]:self.offsets[self.bounds[frame + 1]]])
            dst.write(code[self.offsets[self.bounds[-1]]:])
        return result, data

    def write(self, frame, path):
        """Return frame count, output names, ROI start and inclusive source UIDs."""
        require(type(frame) is int and 0 <= frame < len(self.bounds) - 1, 'frame out of range')
        start, stop = self.bounds[frame:frame + 2]
        keep = list(range(self.start))
        if frame:
            # The initial launch recorded this mapped SBT write just before
            # its submit. Later launches use the same shader binding table.
            keep.append(self.sbt)
        roi = len(keep)
        keep.extend(range(start, stop))
        keep.extend(range(self.bounds[-1], len(self.names)))
        names = [self.names[i] for i in keep]
        chunks = [self.code[:self.offsets[self.device]]]
        external = [full_stream._DATA_HEADER, self.thread]
        data_size = 28
        for uid, old in enumerate(keep[self.device:], self.device):
            chunks.append(self.packet(old))
            if old in self.records:
                padding = bytes(-data_size % 4)
                external.extend([padding, pack('<I', uid), self.records[old]])
                data_size += len(padding) + 4 + len(self.records[old])
        length = sum(map(len, chunks))
        parts = [('0.calls.pvrcbn.part', len(self.header) + 4 + length,
                  [self.header, pack('<I', length), *chunks])]
        if self.records:
            parts.append(('0.data.pvrcbn.part', data_size, external))
        capture_zip.write(path, parts)
        return len(self.bounds) - 1, names, roi, (start, stop - 1)
