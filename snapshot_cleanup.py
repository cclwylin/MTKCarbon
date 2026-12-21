"""Device child teardown for the normalized last-frame window snapshot."""

from struct import unpack_from

from snapshot_vk import OPCODES
from writer import call


# Pools own the command buffers and descriptor sets. Only vkCreateImage
# creates an owned image. The swapchain releases its own images separately.
_ORDER = (
    'CommandPool', 'DescriptorPool', 'Framebuffer', 'Pipeline', 'PipelineCache',
    'PipelineLayout', 'DescriptorSetLayout', 'ShaderModule', 'RenderPass', 'Sampler',
    'ImageView', 'Image', 'Buffer', 'Fence', 'Semaphore', 'Memory',
)
_DESTROY = {kind: OPCODES['vkDestroy' + kind] for kind in _ORDER if kind != 'Memory'}
_DESTROY['Memory'] = OPCODES['vkFreeMemory']
_RELEASE = {op: kind for kind, op in _DESTROY.items()}
_CREATE = {OPCODES['vkCreate' + kind]: kind for kind in _ORDER if kind not in ('Pipeline', 'Memory')}
_CREATE[OPCODES['vkAllocateMemory']] = 'Memory'
_CREATE[OPCODES['vkCreateGraphicsPipelines']] = 'Pipeline'
_CREATE[OPCODES['vkCreateComputePipelines']] = 'Pipeline'
_MAP, _UNMAP = OPCODES['vkMapMemory'], OPCODES['vkUnmapMemory']


def _created(packet, kind):
    # The snapshot decoder has already checked the layout and VkResult.
    # Output tokens are last, except for the trailing eight bytes
    # skipped by the native player for buffer creation and memory allocation.
    if kind != 'Pipeline':
        return unpack_from('<Q', packet, -16 if kind in ('Buffer', 'Memory') else -8)
    # Device and pipeline cache precede createInfoCount. The output array
    # carries the same count after the variable-length create infos.
    count, = unpack_from('<I', packet, 20)
    if (not 0 < count <= (len(packet) - 32) // 8
            or unpack_from('<Q', packet, -8 * (count + 1))[0] != count):
        raise ValueError('invalid snapshot pipeline array')
    return unpack_from(f'<{count}Q', packet, -8 * count)


def device_cleanup(reference, device):
    """Return packets for insertion after device idle and before swapchain teardown."""
    live = {}
    mapped = set()
    # Inspect complete normalized packets so synthetic staging handles and
    # deferred releases match the native player's single handle table.
    for packet, _ in reference:
        op, = unpack_from('<I', packet)
        if op not in _CREATE and op not in _RELEASE and op not in (_MAP, _UNMAP):
            continue
        if unpack_from('<Q', packet, 4)[0] != device:
            raise ValueError('unexpected device in snapshot cleanup')
        if op in _CREATE:
            kind = _CREATE[op]
            for handle in _created(packet, kind):
                if not handle or handle in live:
                    raise ValueError(f'invalid or duplicate snapshot {kind} token')
                live[handle] = kind
            continue

        handle, = unpack_from('<Q', packet, 12)
        if op in _RELEASE:
            if handle and live.pop(handle, None) != _RELEASE[op]:
                raise ValueError('unmatched snapshot object destruction')
            mapped.discard(handle)  # vkFreeMemory also ends any live mapping.
        elif live.get(handle) != 'Memory' or (handle in mapped) != (op == _UNMAP):
            raise ValueError('unmatched snapshot memory mapping')
        elif op == _MAP:
            mapped.add(handle)
        else:
            mapped.remove(handle)

    packets = []
    for handle, kind in sorted(live.items(), key=lambda item: _ORDER.index(item[1])):
        if handle in mapped:
            packets.append(call(_UNMAP, 'QQ', device, handle))
        packets.append(call(_DESTROY[kind], 'QQQ', device, handle, 0))
    return packets
