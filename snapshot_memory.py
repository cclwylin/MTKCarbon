"""Memory checks for moving snapshot Setup packets ahead of frame commands."""

from bisect import bisect_left
from collections import defaultdict
from struct import unpack_from


_TEMP = (1 << 64) - 65536
_REQUIREMENTS = {'BufferRequirements': 'buffer', 'ImageRequirements': 'image'}
_BIND = {'vkBindBufferMemory': 'buffer', 'vkBindImageMemory': 'image'}


def _check(ok, reason):
    if not ok:
        raise ValueError(f'cannot reorder snapshot memory: {reason}')


class MemoryOrder:
    """Fail closed if Setup could alias frame storage or change a mapped write."""

    def __init__(self):
        self.allocations = {}
        self.requirements = {}
        self.ranges = defaultdict(list)
        self.bound = {}
        self.swap_images = set()
        self.mapped = {}  # memory -> pointer
        self.pointers = {}  # pointer -> (memory, mapped length)
        self.written = set()  # allocations already written by frame packets

    def _bind(self, kind, args):
        key = kind, args[kind]
        mem, lo = args['memory'], args['memoryOffset']
        _check(key in self.requirements and key not in self.bound, 'missing requirements or rebind')
        size, alignment = self.requirements[key]
        hi = lo + size
        _check(lo % alignment == 0 and hi <= self.allocations.get(mem, 0), 'invalid binding')
        spans = self.ranges[mem]
        i = bisect_left(spans, (lo, hi))
        _check((not i or spans[i - 1][1] <= lo) and (i == len(spans) or hi <= spans[i][0]),
               'overlapping resource bindings')
        spans.insert(i, (lo, hi))
        self.bound[key] = mem

    def _transfer(self, kind, handle):
        if kind == 'image' and handle in self.swap_images:
            return  # WSI ownership is checked separately.
        mem = self.bound.get((kind, handle))
        _check(mem in self.allocations and mem not in self.written, 'unsafe Setup transfer')

    def observe(self, setup: bool, name: str, args: dict, packet: bytes):
        if name == 'MappedWrite':
            ptr = args['pointer']
            _check(ptr in self.pointers, 'write to unmapped memory')
            mem, length = self.pointers[ptr]
            available = length - args['offset']
            if args['external']:
                # The attachment length is checked by the native reader. All
                # attachments must stay in their original order in Setup.
                _check(setup and mem >= _TEMP and available > 0, 'external frame write')
            else:
                _check(0 < args['size'] <= available, 'write past mapping')
            if setup:
                _check(mem not in self.written, 'Setup write after frame write')
            else:
                _check(mem < _TEMP, 'frame writes scratch memory')
                self.written.add(mem)
        elif name == 'vkAllocateMemory':
            mem, info = args['pMemory'], args['pAllocateInfo']
            _check(setup and mem and mem not in self.allocations and info
                   and info['allocationSize'], 'allocation lifetime')
            self.allocations[mem] = info['allocationSize']
        elif name in _REQUIREMENTS:
            # The decoder checked the header. Use original typed handles here,
            # since the normalized packet renumbers temporary buffer handles.
            key = _REQUIREMENTS[name], args['resource']
            _check(setup and len(packet) == 60 and key not in self.requirements, 'requirements')
            size, alignment = unpack_from('<QQ', packet, 36)
            _check(size and alignment, 'empty requirements')
            self.requirements[key] = size, alignment
        elif name in _BIND:
            _check(setup, 'frame binding')
            self._bind(_BIND[name], args)
        elif name == 'vkMapMemory':
            mem, ptr, size = args['memory'], args['ppData'], args['size']
            _check(setup and ptr and ptr not in self.pointers and mem not in self.mapped
                   and 0 < size <= self.allocations.get(mem, 0) - args['offset'], 'invalid mapping')
            self.mapped[mem] = ptr
            self.pointers[ptr] = mem, size
        elif name == 'vkUnmapMemory':
            mem = args['memory']
            _check(setup and mem in self.mapped and mem not in self.written, 'mapping lifetime')
            del self.pointers[self.mapped.pop(mem)]
        elif name == 'vkFreeMemory':
            mem = args['memory']
            _check(setup and mem in self.allocations and mem >= _TEMP
                   and mem not in self.mapped, 'unsafe free')
            del self.allocations[mem]
        elif name == 'vkGetSwapchainImagesKHR':
            self.swap_images.update(args['pSwapchainImages'] or ())
        elif setup and name in ('vkCmdCopyBuffer', 'vkCmdCopyBufferToImage',
                                'vkCmdFillBuffer', 'vkCmdUpdateBuffer'):
            if 'srcBuffer' in args:
                self._transfer('buffer', args['srcBuffer'])
            if name == 'vkCmdCopyBufferToImage':
                self._transfer('image', args['dstImage'])
            else:
                self._transfer('buffer', args['dstBuffer'])
