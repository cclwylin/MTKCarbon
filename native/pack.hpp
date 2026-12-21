// Shared Carbon little-endian wire primitives. The generated code calls pack()
// recursively for each Vk structure. Use capture-local IDs for pointer identity.
#include <cstdint>
#include <cstring>
#include <type_traits>
template <class T> static void pack(Event &e, const T &value) {
    static_assert(std::is_scalar_v<T> || std::is_union_v<T>);
    e.put(value);
}
static void token(Event &e, const void *value) {
    if (!value) { e.put(uint64_t(0)); return; }
    // Preserve alignment and aliases within a 4 KiB page. Assign each page
    // a capture-local ID instead of writing application argument addresses.
    // The Event lock serializes access to this per-recording table.
    const uintptr_t address = reinterpret_cast<uintptr_t>(value);
    auto &pages = full_layer::recorder().pointerPages;
    const auto base = pages.try_emplace(address >> 12, 0x10000ull + (pages.size() << 12)).first->second;
    e.put(base | (address & 4095));
}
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
static void descriptor_image(Event &e, const VkDescriptorImageInfo *image) {
    token(e, image);
    if (image)
        pack(e, VkDescriptorImageInfo{VK_NULL_HANDLE, image->imageView, image->imageLayout});
}
// vkGetDescriptorEXT may write directly into a mapped descriptor buffer.
// In that case its output has to share the token space of vkMapMemory and
// mapped writes, including the byte offset inside the map.
static void descriptor_output(Event &e, VkDevice device, void *data, size_t size) {
    const auto address = reinterpret_cast<uintptr_t>(data);
    for (const auto &entry : full_layer::recorder().allocations[device].maps) {
        const auto &mapping = entry.second;
        const auto offset = address - reinterpret_cast<uintptr_t>(mapping.address);
        if (offset < mapping.snapshot.size()) {
            if (size > mapping.snapshot.size() - offset)
                e.fail("descriptor exceeds mapped range");
            else
                e.put(uint64_t(address));
            return;
        }
    }
    token(e, data);
}
template <class T, size_t N> static void fixed(Event &e, const T (&values)[N]) {
    e.put(uint64_t(N));
    for (auto &v : values)
        pack(e, v);
}
// Fixed-width fields contain unspecified tails in application query results.
template<size_t N> static void fixed_string(Event &e, const char (&value)[N]) {
    char text[N]{};
    std::memcpy(text, value, strnlen(value, N));
    e.put(uint64_t(N));
    e.bytes(text, N);
}
template<class T, size_t N>
static void fixed_prefix(Event &e, const T (&items)[N], size_t count) {
    e.put(uint64_t(N));
    for (size_t i = 0; i < N; ++i) {
        if (i < count) pack(e, items[i]);
        else pack(e, T{});
    }
}

// Skip optional output chains that our recorder cannot reproduce.
static bool query_chain(const void *next) {
    auto p = static_cast<const VkBaseOutStructure *>(next);
    unsigned depth = 0;
    for (; p; p = p->pNext) {
        if (++depth > 16) return false;
        switch (p->sType) {
        case VK_STRUCTURE_TYPE_FORMAT_PROPERTIES_3:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MULTIVIEW_PROPERTIES:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MULTIVIEW_FEATURES:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_BUFFER_FEATURES_EXT:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MUTABLE_DESCRIPTOR_TYPE_FEATURES_EXT:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_4_FEATURES:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_6_FEATURES:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_TRACING_PIPELINE_PROPERTIES_KHR:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_FEATURES_EXT:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_2_FEATURES_EXT:
        case VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTENDED_DYNAMIC_STATE_3_FEATURES_EXT:
            break;
        default:
            return false;
        }
    }
    return true;
}

// The size query ignores source and destination objects, scratch space and
// payload addresses. Do not read those fields or follow ignored pointers.
struct SizeQuery {
    VkAccelerationStructureBuildGeometryInfoKHR info{};
    std::vector<VkAccelerationStructureGeometryKHR> geometries;

    bool init(const VkAccelerationStructureBuildGeometryInfoKHR &src) {
        if (src.pNext || !src.geometryCount || src.geometryCount > 4096 || !src.pGeometries)
            return false;
        // The replay skip length assumes all geometries use the same layout.
        geometries.resize(src.geometryCount);
        for (uint32_t i = 0; i < src.geometryCount; ++i) {
            if (src.pGeometries[i].geometryType != src.pGeometries[0].geometryType ||
                !copy(geometries[i], src.pGeometries[i])) return false;
        }
        info.sType = src.sType;
        info.type = src.type;
        info.flags = src.flags;
        info.geometryCount = src.geometryCount;
        info.pGeometries = geometries.data();
        return true;
    }

    static bool copy(VkAccelerationStructureGeometryKHR &geometry,
                     const VkAccelerationStructureGeometryKHR &g) {
        if (g.pNext) return false;
        geometry.sType = g.sType;
        geometry.geometryType = g.geometryType;
        geometry.flags = g.flags;
        if (g.geometryType == VK_GEOMETRY_TYPE_TRIANGLES_KHR) {
            const auto &t = g.geometry.triangles;
            if (t.pNext) return false;
            auto &d = geometry.geometry.triangles;
            d.sType = t.sType;
            d.vertexFormat = t.vertexFormat;
            d.vertexStride = t.vertexStride;
            d.maxVertex = t.maxVertex;
            d.indexType = t.indexType;
            // Only the presence of a transform affects this query.
            if (t.transformData.deviceAddress) d.transformData.deviceAddress = 0x10000;
        } else if (g.geometryType == VK_GEOMETRY_TYPE_AABBS_KHR) {
            const auto &aabbs = g.geometry.aabbs;
            if (aabbs.pNext) return false;
            geometry.geometry.aabbs = {aabbs.sType, nullptr, {}, aabbs.stride};
        } else if (g.geometryType == VK_GEOMETRY_TYPE_INSTANCES_KHR) {
            const auto &instances = g.geometry.instances;
            if (instances.pNext) return false;
            geometry.geometry.instances = {instances.sType, nullptr, instances.arrayOfPointers, {}};
        } else {
            return false;
        }
        return true;
    }
};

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
    // Keep the loader tag when it is the only item. Never serialize private
    // loader pointers or hide an application feature chain behind them.
    auto first = p;
    while (p && (p->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO ||
                 p->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO))
        p = p->pNext;
    if (!p && first) {
        token(e, first);
        e.put(first->sType);
        return;
    }
    token(e, p);
    if (p && !pack_chain(e, p)) {
        std::fprintf(stderr, "MTKCarbon: unknown pNext %u\n", unsigned(p->sType));
        e.fail("unsupported pNext");
    }
}

// The per-instance manifest includes optional pNext data for *2 queries.
static void device_manifest(Event &e, VkInstance instance, const DeviceManifest &m) {
    e.opcode(0x04020000);
    e.put(instance);
    e.put(uint64_t(1));
    e.put(m.gpu);
    e.put(uint32_t(104));
    e.put(uint64_t(m.extensions.size()));
    for (const auto &extension : m.extensions) pack(e, extension);
    e.inManifest = true;
    e.put(uint32_t(122));
    pack(e, m.properties);
    e.put(uint32_t(123));
    pack(e, m.memory);
    e.put(uint32_t(125));
    pack(e, m.features);
    e.put(uint32_t(124));
    e.put(uint64_t(m.queues.size()));
    for (const auto &q : m.queues) pack(e, q);
    e.inManifest = false;
    e.put(uint32_t(0));
}

template <class T>
static void requirements(Event &e, int index, VkDevice device, T resource,
                         const VkMemoryRequirements &req,
                         const std::vector<VkSparseImageMemoryRequirements> &sparse = {}) {
    e.opcode(0x04020000 + index);
    e.put(device);
    e.put(resource);
    e.put(uint32_t(127));
    e.put(uint32_t(VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2));
    e.put(uint64_t(0));
    e.put(req.size);
    e.put(req.alignment);
    e.put(req.memoryTypeBits);
    if (!sparse.empty()) {
        e.put(uint32_t(128));
        e.put(uint64_t(sparse.size()));
        for (const auto &entry : sparse) {
            // Legacy query, represented with a zero sType and null chain.
            e.put(uint32_t(0));
            e.put(uint64_t(0));
            pack(e, entry);
        }
    }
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
static void pack_template(Event &e, const PushTemplates::Layout *info, const void *data) {
    if (!data || !info) {
        e.fail("unknown push descriptor template");
        return;
    }
    token(e, data);
    e.put(uint64_t(2 * info->entries.size()));
    for (const auto &entry : info->entries) {
        e.put(entry.descriptorType);
        e.put(entry.descriptorCount);
    }
    for (const auto &entry : info->entries) {
        auto type = entry.descriptorType;
        if (type == VK_DESCRIPTOR_TYPE_INLINE_UNIFORM_BLOCK) {
            e.bytes(static_cast<const uint8_t *>(data) + entry.offset, entry.descriptorCount);
            continue;
        }
        for (uint32_t i = 0; i < entry.descriptorCount; ++i) {
            const auto *src = static_cast<const uint8_t *>(data) + entry.offset + i * entry.stride;
            if (entry.stride == sizeof(uint64_t)) {
                // Texel buffer view or acceleration structure handle.
                uint64_t value;
                std::memcpy(&value, src, sizeof value);
                e.put(value);
            } else if (PushTemplates::buffer(type)) {
                VkDescriptorBufferInfo value;
                std::memcpy(&value, src, sizeof value);
                pack(e, value);
            } else {
                VkDescriptorImageInfo value{};
                if (type == VK_DESCRIPTOR_TYPE_SAMPLER || type == VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER)
                    std::memcpy(&value.sampler, src + offsetof(VkDescriptorImageInfo, sampler), sizeof value.sampler);
                if (type != VK_DESCRIPTOR_TYPE_SAMPLER) {
                    std::memcpy(&value.imageView, src + offsetof(VkDescriptorImageInfo, imageView), sizeof value.imageView);
                    std::memcpy(&value.imageLayout, src + offsetof(VkDescriptorImageInfo, imageLayout), sizeof value.imageLayout);
                }
                pack(e, value);
            }
        }
    }
}

static void pack_push(Event &e, VkDescriptorUpdateTemplate handle, VkPipelineLayout layout,
                      uint32_t set, const void *data) {
    const auto *info = pushTemplates.find(handle, layout, set);
    pack_template(e, info, data);
}
