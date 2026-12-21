// The field readers below run on an aligned local copy of each value.
// Allocation lifetimes end after execution of the enclosing Vulkan call.
static void *read_chain(Stream &);

template <class T> static void unpack(Stream &s, T &v) {
    static_assert(std::is_scalar_v<T> || std::is_union_v<T>);
    if constexpr (std::is_pointer_v<T>)
        v = reinterpret_cast<T>(s.lookup(s.get<uint64_t>()));
    else
        v = s.get<T>();
}
template <class T> static T *read_object(Stream &s) {
    T *p = s.alloc<T>();
    unpack(s, *p);
    return p;
}
template <class T> static T *read_pointer(Stream &s, int64_t count = -1) {
    if (!s.get<uint64_t>())
        return nullptr;
    if (count < 0)
        return read_object<T>(s);
    s.count(count);
    auto p = s.alloc<T>(count);
    for (int64_t i = 0; i < count; ++i)
        unpack(s, p[i]);
    return p;
}
// For non-combined descriptors the sampler token can be uninitialized.
// Consume that field without trying to look it up as a Vulkan object.
static VkDescriptorImageInfo *read_descriptor_image(Stream &s) {
    if (!s.get<uint64_t>())
        return nullptr;
    auto image = s.alloc<VkDescriptorImageInfo>();
    s.skip(sizeof(uint64_t));
    unpack(s, image->imageView);
    unpack(s, image->imageLayout);
    return image;
}

// Carbon can serialize pInheritanceInfo even when Vulkan ignores it.
// Consume the wire fields for a primary buffer without resolving garbage
// renderPass/framebuffer values or passing any inheritance to the driver.
static VkCommandBufferBeginInfo *read_begin(Stream &s, VkCommandBuffer commandBuffer) {
    if (!s.primaryBuffers.count(commandBuffer))
        return read_pointer<VkCommandBufferBeginInfo>(s);
    s.require(s.get<uint64_t>(), "missing command buffer begin info");
    auto info = s.alloc<VkCommandBufferBeginInfo>();
    unpack(s, info->sType);
    info->pNext = read_chain(s);
    unpack(s, info->flags);
    if (s.get<uint64_t>()) {
        s.skip(4); // inheritance sType
        read_chain(s);
        s.skip(32); // two 64-bit handle tokens and four 32-bit fields
    }
    return info;
}

template <class T> static const uint32_t *read_families(Stream &s, const T &info) {
    VkSharingMode mode;
    if constexpr (std::is_same_v<T, VkSwapchainCreateInfoKHR>)
        mode = info.imageSharingMode;
    else
        mode = info.sharingMode;
    if (mode == VK_SHARING_MODE_EXCLUSIVE && s.peek<uint64_t>() && s.peek<uint64_t>(8) == 0) {
        s.skip(16);
        return nullptr;
    }
    return read_pointer<uint32_t>(s, info.queueFamilyIndexCount);
}
template <class T, size_t N> static void read_fixed(Stream &s, T (&v)[N]) {
    s.count(N);
    for (auto &e : v)
        unpack(s, e);
}
static void read_geometry(Stream &s, VkAccelerationStructureGeometryKHR &a) {
    switch (a.geometryType) {
    case VK_GEOMETRY_TYPE_TRIANGLES_KHR:
        unpack(s, a.geometry.triangles);
        break;
    case VK_GEOMETRY_TYPE_AABBS_KHR:
        unpack(s, a.geometry.aabbs);
        break;
    case VK_GEOMETRY_TYPE_INSTANCES_KHR:
        unpack(s, a.geometry.instances);
        break;
    default:
        throw std::runtime_error("unsupported geometry type");
    }
}
static auto read_ranges(Stream &s, uint32_t count,
                        const VkAccelerationStructureBuildGeometryInfoKHR *info) {
    s.require(info && s.get<uint64_t>(), "missing AS range table");
    s.count(count);
    auto p = s.alloc<const VkAccelerationStructureBuildRangeInfoKHR *>(count);
    for (uint32_t i = 0; i < count; ++i)
        p[i] = read_pointer<VkAccelerationStructureBuildRangeInfoKHR>(s, info[i].geometryCount);
    return p;
}

static const void *read_push(Stream &s, VkDescriptorUpdateTemplate handle, VkPipelineLayout layout,
                             uint32_t set) {
    s.require(s.pushTemplates.matches(handle, layout, set) && s.get<uint64_t>(),
              "invalid push descriptor template arguments");
    for (auto field : PushTemplates::prefix)
        s.require(s.get<uint32_t>() == field, "invalid push template payload");
    auto buffers = s.alloc<VkDescriptorBufferInfo>(2);
    for (unsigned i = 0; i < 2; ++i) {
        auto &entry = buffers[i];
        unpack(s, entry);
        auto size = s.sizes.at(uint64_t(entry.buffer));
        s.require(entry.offset < size && entry.range &&
                  (entry.range == VK_WHOLE_SIZE || entry.range <= size - entry.offset),
                  "invalid push descriptor buffer range");
    }
    return buffers;
}
