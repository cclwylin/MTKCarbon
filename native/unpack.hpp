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

static const void *read_template(Stream &s, const PushTemplates::Layout *info, bool repeatedToken = false) {
    auto token = s.get<uint64_t>();
    s.require(info && token && (!repeatedToken || s.get<uint64_t>() == token),
              "invalid push descriptor template arguments");
    s.count(info->entries.size() * 2);
    for (const auto &entry : info->entries)
        s.require(s.get<VkDescriptorType>() == entry.descriptorType &&
                  s.get<uint32_t>() == entry.descriptorCount, "invalid push template payload");

    // Reconstruct the original sparse layout in aligned, zeroed storage.
    auto data = reinterpret_cast<uint8_t *>(s.alloc<uint64_t>((info->size() + 7) / 8));
    for (const auto &entry : info->entries) {
        auto type = entry.descriptorType;
        if (type == VK_DESCRIPTOR_TYPE_INLINE_UNIFORM_BLOCK) {
            for (uint32_t i = 0; i < entry.descriptorCount; i += 4) {
                auto word = s.get<uint32_t>();
                std::memcpy(data + entry.offset + i, &word, sizeof word);
            }
            if (&entry == &info->entries.front() && std::getenv("MTK_VERBOSE"))
                std::fprintf(stderr, "MTKCarbon: inline uniform template payload\n");
            continue;
        }
        for (uint32_t i = 0; i < entry.descriptorCount; ++i) {
            auto dst = data + entry.offset + i * entry.stride;
            if (entry.stride == sizeof(uint64_t)) {
                auto value = s.lookup(s.get<uint64_t>());
                s.require(value, "missing push descriptor handle");
                std::memcpy(dst, &value, sizeof value);
            } else if (PushTemplates::buffer(type)) {
                VkDescriptorBufferInfo buffer;
                unpack(s, buffer);
                auto it = s.sizes.find(uint64_t(buffer.buffer));
                s.require(it != s.sizes.end() && buffer.offset < it->second && buffer.range &&
                          (buffer.range == VK_WHOLE_SIZE || buffer.range <= it->second - buffer.offset),
                          "invalid push descriptor buffer range");
                std::memcpy(dst, &buffer, sizeof buffer);
            } else {
                VkDescriptorImageInfo image{};
                if (type == VK_DESCRIPTOR_TYPE_SAMPLER || type == VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER)
                    unpack(s, image.sampler);
                else
                    s.skip(sizeof(VkSampler));
                if (type != VK_DESCRIPTOR_TYPE_SAMPLER) {
                    unpack(s, image.imageView);
                    unpack(s, image.imageLayout);
                } else {
                    s.skip(sizeof(VkImageView) + sizeof(VkImageLayout));
                }
                std::memcpy(dst, &image, sizeof image);
            }
        }
    }
    return data;
}

static const void *read_push(Stream &s, VkDescriptorUpdateTemplate handle, VkPipelineLayout layout,
                             uint32_t set, bool repeatedToken = false) {
    const auto *info = s.pushTemplates.find(handle, layout, set);
    return read_template(s, info, repeatedToken);
}
