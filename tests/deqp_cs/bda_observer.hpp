// Test-only memory placement for single-device dEQP BDA workloads on
// Linux x86-64 lavapipe. Called below each recorder and each player.
// Neither mapped payloads nor returned buffer addresses are rewritten.
bool bdaPlacement() {
    static const bool enabled = [] {
        const char *flag = std::getenv("MTK_CS_BDA_PLACEMENT");
        return flag && !std::strcmp(flag, "1");
    }();
    return enabled;
}

constexpr auto hostType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;
constexpr VkDeviceSize bdaSlot = 64ull << 20;
constexpr uintptr_t bdaStart = 0x250021000000ull;
VkPhysicalDevice bdaGpu;
VkDeviceSize pageSize, allocatedBytes;
unsigned allocatedCount, addressQueries;
PFN_vkGetPhysicalDeviceExternalBufferProperties externalBuffer;
PFN_vkGetMemoryHostPointerPropertiesEXT hostProperties;
PFN_vkGetBufferMemoryRequirements bufferRequirements;

struct Page {
    void *base;
    VkDeviceSize bytes, logical;
    uint32_t memoryType;
    bool bound;
};
struct Buffer { VkDeviceSize size; VkDeviceMemory memory; VkDeviceSize offset; };
std::unordered_map<VkDeviceMemory, Page> pages;
std::unordered_map<VkBuffer, Buffer> buffers;

[[noreturn]] void bdaFail(const char *reason) {
    std::fprintf(stderr, "MTK BDA placement: %s\n", reason);
    std::exit(3);
}

void enableBdaHost(VkPhysicalDevice gpu, VkDeviceCreateInfo &cfg, std::vector<const char *> &extensions) {
    auto properties = reinterpret_cast<PFN_vkGetPhysicalDeviceProperties2>(
        gi(instance, "vkGetPhysicalDeviceProperties2"));
    auto features = reinterpret_cast<PFN_vkGetPhysicalDeviceFeatures2>(
        gi(instance, "vkGetPhysicalDeviceFeatures2"));
    externalBuffer = reinterpret_cast<PFN_vkGetPhysicalDeviceExternalBufferProperties>(
        gi(instance, "vkGetPhysicalDeviceExternalBufferProperties"));
    if (!properties || !features || !externalBuffer || bdaGpu) bdaFail("expected one Vulkan device");
    auto enumerate = reinterpret_cast<PFN_vkEnumerateDeviceExtensionProperties>(
        gi(instance, "vkEnumerateDeviceExtensionProperties"));
    uint32_t count = 0;
    if (!enumerate || enumerate(gpu, nullptr, &count, nullptr) != VK_SUCCESS || count > 4096)
        bdaFail("cannot enumerate device extensions");
    std::vector<VkExtensionProperties> available(count);
    if (enumerate(gpu, nullptr, &count, available.data()) != VK_SUCCESS)
        bdaFail("incomplete device extension list");
    bool supported = false;
    for (auto &e : available)
        if (!std::strcmp(e.extensionName, VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME)) supported = true;
    if (!supported) bdaFail("missing VK_EXT_external_memory_host");
    VkPhysicalDeviceExternalMemoryHostPropertiesEXT ext{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_MEMORY_HOST_PROPERTIES_EXT, nullptr, 0};
    VkPhysicalDeviceDriverProperties driver{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES, &ext, {}, {}, {}, {}};
    VkPhysicalDeviceProperties2 props{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, &driver, {}};
    properties(gpu, &props);
    VkPhysicalDeviceBufferDeviceAddressFeatures bda{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_BUFFER_DEVICE_ADDRESS_FEATURES, nullptr, 0, 0, 0};
    VkPhysicalDeviceFeatures2 support{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, &bda, {}};
    features(gpu, &support);
    if (driver.driverID != VK_DRIVER_ID_MESA_LLVMPIPE || !bda.bufferDeviceAddress ||
        props.properties.apiVersion < VK_API_VERSION_1_2) bdaFail("requires lavapipe with BDA");
    long osPage = sysconf(_SC_PAGESIZE);
    pageSize = ext.minImportedHostPointerAlignment;
    if (osPage <= 0 || !pageSize || (pageSize & (pageSize - 1)) || pageSize > bdaSlot ||
        bdaStart % pageSize || bdaStart % osPage || bdaSlot % osPage)
        bdaFail("invalid host alignment");
    if (pageSize < VkDeviceSize(osPage)) pageSize = osPage;
    bdaGpu = gpu;
    for (unsigned i = 0; i < cfg.enabledExtensionCount; ++i) {
        if (!std::strcmp(cfg.ppEnabledExtensionNames[i], VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME)) return;
        extensions.push_back(cfg.ppEnabledExtensionNames[i]);
    }
    extensions.push_back(VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME);
    cfg.enabledExtensionCount = extensions.size();
    cfg.ppEnabledExtensionNames = extensions.data();
}

void resolveBdaHost(VkDevice dev) {
    bufferRequirements = reinterpret_cast<PFN_vkGetBufferMemoryRequirements>(
        gd(dev, "vkGetBufferMemoryRequirements"));
    hostProperties = reinterpret_cast<PFN_vkGetMemoryHostPointerPropertiesEXT>(
        gd(dev, "vkGetMemoryHostPointerPropertiesEXT"));
    if (!bufferRequirements || !hostProperties || !nextCreateBuffer || !nextBindBufferMemory ||
        !nextGetBufferDeviceAddress ||
        !nextDestroyBuffer || !nextDestroyDevice || !nextAllocateMemory || !nextFreeMemory)
        bdaFail("missing device function");
}

VkResult CreateBuffer(VkDevice dev, const VkBufferCreateInfo *info, const VkAllocationCallbacks *a,
                      VkBuffer *out) {
    if (!(info->usage & VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT))
        return nextCreateBuffer(dev, info, a, out);
    if (info->pNext || info->flags || !info->size || info->size > bdaSlot) bdaFail("unsupported buffer");
    VkPhysicalDeviceExternalBufferInfo query{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_BUFFER_INFO,
                                            nullptr, info->flags, info->usage, hostType};
    VkExternalBufferProperties props{VK_STRUCTURE_TYPE_EXTERNAL_BUFFER_PROPERTIES, nullptr, {}};
    externalBuffer(bdaGpu, &query, &props);
    const auto &p = props.externalMemoryProperties;
    if (!(p.compatibleHandleTypes & hostType) ||
        !(p.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT) ||
        (p.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_DEDICATED_ONLY_BIT))
        bdaFail("unsupported host import");
    VkExternalMemoryBufferCreateInfo host{VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO,
                                          nullptr, hostType};
    auto cfg = *info;
    cfg.pNext = &host;
    auto result = nextCreateBuffer(dev, &cfg, a, out);
    if (result == VK_SUCCESS) buffers[*out] = {info->size, VK_NULL_HANDLE, 0};
    return result;
}

VkResult allocateBdaHost(VkDevice dev, const VkMemoryAllocateInfo *info,
                         const VkAllocationCallbacks *a, VkDeviceMemory *out) {
    auto *flags = static_cast<const VkMemoryAllocateFlagsInfo *>(info->pNext);
    if (!flags || flags->sType != VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO ||
        !(flags->flags & VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT))
        return nextAllocateMemory(dev, info, a, out);
    if (flags->pNext || flags->flags != VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT ||
        !info->allocationSize || info->allocationSize > bdaSlot || allocatedCount >= 65536)
        bdaFail("unsupported allocation");
    VkDeviceSize bytes = ((info->allocationSize + pageSize - 1) / pageSize) * pageSize;
    if (allocatedBytes + bytes > (512ull << 20)) bdaFail("live allocation limit");
    // A hint only. Never replace an existing mapping or silently change slots.
    auto *hint = reinterpret_cast<void *>(bdaStart + allocatedCount * bdaSlot);
    void *base = mmap(hint, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (base != hint) {
        if (base != MAP_FAILED) munmap(base, bytes);
        bdaFail("allocation slot unavailable");
    }
    VkMemoryHostPointerPropertiesEXT props{VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT, nullptr, 0};
    if (hostProperties(dev, hostType, base, &props) != VK_SUCCESS || info->memoryTypeIndex >= 32 ||
        !(props.memoryTypeBits & (1u << info->memoryTypeIndex))) {
        munmap(base, bytes);
        bdaFail("incompatible memory type");
    }
    VkImportMemoryHostPointerInfoEXT host{VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT,
                                          info->pNext, hostType, base};
    auto cfg = *info;
    cfg.pNext = &host;
    cfg.allocationSize = bytes;
    auto result = nextAllocateMemory(dev, &cfg, a, out);
    if (result != VK_SUCCESS) {
        munmap(base, bytes);
        bdaFail("host import failed");
    }
    pages[*out] = {base, bytes, info->allocationSize, info->memoryTypeIndex, false};
    std::fprintf(stderr, "MTK BDA allocation %zu %zu\n", size_t(allocatedCount), size_t(info->allocationSize));
    ++allocatedCount;
    allocatedBytes += bytes;
    return result;
}

void freeBdaHost(VkDeviceMemory mem) {
    auto it = pages.find(mem);
    if (it == pages.end()) return;
    if (munmap(it->second.base, it->second.bytes)) bdaFail("unmap failed");
    allocatedBytes -= it->second.bytes;
    pages.erase(it);
}

VkResult BindBufferMemory(VkDevice dev, VkBuffer buf, VkDeviceMemory mem, VkDeviceSize offset) {
    auto b = buffers.find(buf);
    auto p = pages.find(mem);
    if ((b == buffers.end()) != (p == pages.end())) bdaFail("buffer import mismatch");
    if (p != pages.end()) {
        // Keep the original binding offset, even for offset_nonzero. Never
        // share one page-guard shadow page between two addressable buffers.
        const auto &page = p->second;
        VkMemoryRequirements req{};
        bufferRequirements(dev, buf, &req);
        if (page.bound || !req.alignment || offset % req.alignment ||
            !(req.memoryTypeBits & (1u << page.memoryType)) || offset > page.logical ||
            req.size < b->second.size || req.size > page.logical - offset)
            bdaFail("incompatible buffer binding");
    }
    auto result = nextBindBufferMemory(dev, buf, mem, offset);
    if (result == VK_SUCCESS && b != buffers.end()) {
        p->second.bound = true;
        b->second.memory = mem;
        b->second.offset = offset;
    }
    return result;
}

VkDeviceAddress GetBufferDeviceAddress(VkDevice dev, const VkBufferDeviceAddressInfo *info) {
    const auto address = nextGetBufferDeviceAddress(dev, info);
    auto b = buffers.find(info->buffer);
    if (b == buffers.end()) bdaFail("unknown addressable buffer");
    auto p = pages.find(b->second.memory);
    if (p == pages.end() || address != uintptr_t(p->second.base) + b->second.offset)
        bdaFail("driver address disagrees with imported binding");
    // Check the order of actual device queries in all five processes, too.
    std::fprintf(stderr, "MTK BDA query %zu %zu\n",
                 size_t((uintptr_t(p->second.base) - bdaStart) / bdaSlot), size_t(b->second.offset));
    ++addressQueries;
    return address;
}

void DestroyBuffer(VkDevice dev, VkBuffer buf, const VkAllocationCallbacks *a) {
    buffers.erase(buf);
    nextDestroyBuffer(dev, buf, a);
}

void DestroyDevice(VkDevice dev, const VkAllocationCallbacks *a) {
    if (!addressQueries || !pages.empty() || allocatedBytes || !buffers.empty())
        bdaFail("incomplete device lifetime");
    nextDestroyDevice(dev, a);
    std::fprintf(stderr, "MTK BDA placement verified %u allocations, %u queries\n",
                 allocatedCount, addressQueries);
}
