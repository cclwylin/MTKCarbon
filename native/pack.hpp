// Shared Carbon little-endian wire primitives. The generated code calls pack()
// recursively for each Vk structure. Pointer values here are presence markers.
#include <cstdint>
#include <cstring>
#include <type_traits>
template <class T> static void pack(Event &e, const T &value) {
    static_assert(std::is_scalar_v<T> || std::is_union_v<T>);
    e.put(value);
}
static void token(Event &e, const void *value) { e.put(uint64_t(value ? 0x10000 : 0)); }
template <class T> static void pointer(Event &e, const T *data, int64_t count, bool output = false) {
    if (!output)
        token(e, data);
    if (!data)
        return;
    if (count < 0) {
        pack(e, *data);
        return;
    }
    e.put(uint64_t(count));
    for (int64_t i = 0; i < count; ++i)
        pack(e, data[i]);
}
template <class T, size_t N> static void fixed(Event &e, const T (&values)[N]) {
    e.put(uint64_t(N));
    for (auto &v : values)
        pack(e, v);
}
static void blob(Event &e, const void *p, size_t size, bool output = false) {
    if (!output)
        token(e, p);
    if (!p)
        return;
    e.put(uint64_t(size));
    e.bytes(p, size);
    const uint32_t zero = 0;
    e.bytes(&zero, (-size) & 3);
}
static void string_value(Event &e, const char *p) { blob(e, p, p ? strlen(p) : 0); }
static void strings(Event &e, const char *const *v, uint32_t n) {
    token(e, v);
    if (!v)
        return;
    e.put(uint64_t(n));
    for (uint32_t i = 0; i < n; ++i)
        string_value(e, v[i]);
}
static bool pack_chain(Event &, const VkBaseInStructure *);
static void chain(Event &e, const void *next) {
    auto p = static_cast<const VkBaseInStructure *>(next);
    // Vulkan loader inserts private links into the chain.
    while (p && (p->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO ||
                 p->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO))
        p = p->pNext;
    token(e, p);
    if (p && !pack_chain(e, p)) {
        std::fprintf(stderr, "MTKCarbon: unknown pNext %u\n", unsigned(p->sType));
        e.fail("unsupported pNext");
    }
}

// Carbon wraps the 1.0 query results in their corresponding *2 structures.
// No optional extension data has been queried, so every pNext is null.
static void device_manifest(Event &e, VkInstance instance, const DeviceManifest &m) {
    e.put(uint32_t(0x04020000));
    e.put(instance);
    e.put(uint64_t(1));
    e.put(m.gpu);
    e.put(uint32_t(104));
    e.put(uint64_t(m.extensions.size()));
    for (const auto &extension : m.extensions) pack(e, extension);
    auto wrapped = [&](VkStructureType type, const auto &value) {
        e.put(type);
        e.put(uint64_t(0));
        pack(e, value);
    };
    e.put(uint32_t(122));
    wrapped(VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, m.properties);
    e.put(uint32_t(123));
    wrapped(VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2, m.memory);
    e.put(uint32_t(125));
    wrapped(VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, m.features);
    e.put(uint32_t(124));
    e.put(uint64_t(m.queues.size()));
    for (const auto &q : m.queues) wrapped(VK_STRUCTURE_TYPE_QUEUE_FAMILY_PROPERTIES_2, q);
    e.put(uint32_t(0));
}

template <class T>
static void requirements(Event &e, int index, VkDevice device, T resource,
                         const VkMemoryRequirements &req) {
    e.put(uint32_t(0x04020000 + index));
    e.put(device);
    e.put(resource);
    e.put(uint32_t(127));
    e.put(uint32_t(VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2));
    e.put(uint64_t(0));
    e.put(req.size);
    e.put(req.alignment);
    e.put(req.memoryTypeBits);
    e.put(uint32_t(0));
}
static void geometry(Event &e, const VkAccelerationStructureGeometryKHR &a) {
    switch (a.geometryType) {
    case VK_GEOMETRY_TYPE_TRIANGLES_KHR:
        pack(e, a.geometry.triangles);
        break;
    case VK_GEOMETRY_TYPE_AABBS_KHR:
        pack(e, a.geometry.aabbs);
        break;
    case VK_GEOMETRY_TYPE_INSTANCES_KHR:
        pack(e, a.geometry.instances);
        break;
    default:
        e.fail("unsupported geometry");
    }
}
static void ranges(Event &e, uint32_t count, const VkAccelerationStructureBuildGeometryInfoKHR *info,
                   const VkAccelerationStructureBuildRangeInfoKHR *const *pp) {
    token(e, pp);
    if (!pp)
        return;
    e.put(uint64_t(count));
    for (uint32_t i = 0; i < count; ++i)
        pointer(e, pp[i], info[i].geometryCount);
}

#include "push_template.hpp"
// The Event lock serializes updates to this registry.
static PushTemplates pushTemplates;
static void pack_push(Event &e, VkDescriptorUpdateTemplate handle, VkPipelineLayout layout,
                      uint32_t set, const void *data) {
    if (!data || !pushTemplates.matches(handle, layout, set)) {
        e.fail("unknown push descriptor template");
        return;
    }
    token(e, data);
    e.put(PushTemplates::prefix);
    VkDescriptorBufferInfo buffers[2];
    std::memcpy(buffers, data, sizeof buffers);
    for (const auto &buffer : buffers)
        pack(e, buffer);
}
