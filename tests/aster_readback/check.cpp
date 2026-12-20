// Test helper for trusted, single-device, single-queue lavapipe traces only.
// MTK_CHECK_SIZE selects a unique live buffer by its declared size. If several
// match, MTK_CHECK_ORDINAL selects the 1-based index in creation order.
// MTK_CHECK_RAW identifies the output file for the last completed readback.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>

namespace {
VkInstance instance;
VkDevice device;
PFN_vkGetInstanceProcAddr gi;
PFN_vkGetDeviceProcAddr gd;
PFN_GetPhysicalDeviceProcAddr gp;
#define HOOKS(F) F(CreateBuffer) F(DestroyBuffer) F(BindBufferMemory) F(MapMemory) F(UnmapMemory) F(QueueWaitIdle) F(InvalidateMappedMemoryRanges)
#define NEXT(name) PFN_vk##name next##name;
HOOKS(NEXT)
#undef NEXT
struct Mapping { char *bytes; VkDeviceSize offset, size; };
std::unordered_map<VkDeviceMemory, Mapping> mapped;
VkBuffer target;
VkDeviceMemory memory;
VkDeviceSize base, size;
unsigned matches, waits, written;
unsigned frameCount = 1, skipWaits = 0, stride = 1;
static unsigned number(const char* name, unsigned fallback) {
    const char* s = std::getenv(name);
    return s ? std::strtoul(s, nullptr, 10) : fallback;
}

template<class T> T *findLink(const void *p, VkStructureType type) {
    for (auto *v = static_cast<T *>(const_cast<void *>(p)); v;
         v = static_cast<T *>(const_cast<void *>(v->pNext))) {
        if (v->sType == type && v->function == VK_LAYER_LINK_INFO) return v;
    }
    return nullptr;
}

VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *alloc, VkInstance *out) {
    auto *link = findLink<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    gi = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    gp = link->u.pLayerInfo->pfnNextGetPhysicalDeviceProcAddr;
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;
    auto result = reinterpret_cast<PFN_vkCreateInstance>(gi(nullptr,"vkCreateInstance"))(info,alloc,out);
    if (result == VK_SUCCESS) instance = *out;
    return result;
}

VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info, const VkAllocationCallbacks *alloc, VkDevice *out) {
    auto *link = findLink<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    gd = layer->pfnNextGetDeviceProcAddr;
    auto create = reinterpret_cast<PFN_vkCreateDevice>(layer->pfnNextGetInstanceProcAddr(instance,"vkCreateDevice"));
    link->u.pLayerInfo = layer->pNext;
    auto result = create(gpu,info,alloc,out);
    if (result == VK_SUCCESS) {
        device = *out;
        frameCount = number("MTK_CHECK_FRAMES", 1);
        skipWaits = number("MTK_CHECK_SKIP", 0);
        stride = number("MTK_CHECK_STRIDE", 1);
#define RESOLVE(name) next##name = reinterpret_cast<PFN_vk##name>(gd(device,"vk" #name));
        HOOKS(RESOLVE)
#undef RESOLVE
        const auto *want = std::getenv("MTK_CHECK_SIZE");
        if (want) size = std::strtoull(want,nullptr,10);
    }
    return result;
}

VkResult CreateBuffer(VkDevice dev, const VkBufferCreateInfo *i, const VkAllocationCallbacks *a, VkBuffer *out) {
    auto result = nextCreateBuffer(dev,i,a,out);
    if (result == VK_SUCCESS && i->size == size && size && size <= (64u<<20)) {
        auto ordinal = std::getenv("MTK_CHECK_ORDINAL");
        if (++matches == (ordinal ? std::strtoul(ordinal,nullptr,10) : 1)) target = *out;
    }
    return result;
}
void DestroyBuffer(VkDevice dev, VkBuffer b, const VkAllocationCallbacks *a) {
    if (b == target) {
        target = VK_NULL_HANDLE;
        memory = VK_NULL_HANDLE;
        // SNL creates and retires a new staging buffer for every image.
        if (frameCount > 1) matches = number("MTK_CHECK_ORDINAL", 1) - 1;
    }
    nextDestroyBuffer(dev,b,a);
}
VkResult BindBufferMemory(VkDevice dev, VkBuffer b, VkDeviceMemory m, VkDeviceSize offset) {
    auto result = nextBindBufferMemory(dev,b,m,offset);
    if (result == VK_SUCCESS && b == target) { memory = m; base = offset; }
    return result;
}
VkResult MapMemory(VkDevice dev,VkDeviceMemory m,VkDeviceSize offset,VkDeviceSize n,VkMemoryMapFlags flags,void **out) {
    auto result = nextMapMemory(dev,m,offset,n,flags,out);
    if (result == VK_SUCCESS) mapped[m] = {static_cast<char *>(*out),offset,n};
    return result;
}
void UnmapMemory(VkDevice dev, VkDeviceMemory m) {
    mapped.erase(m);
    nextUnmapMemory(dev,m);
}
// In the pinned dEQP blend batch, each render uses its own 32x32 staging
// buffer. Observe the same bytes the test reads after the transfer fence.
VkResult InvalidateMappedMemoryRanges(VkDevice dev, uint32_t count,
                                      const VkMappedMemoryRange *ranges) {
    VkResult result = nextInvalidateMappedMemoryRanges(dev,count,ranges);
    if (result != VK_SUCCESS || !memory || size != 4096) return result;
    const char* path = std::getenv("MTK_CHECK_RAW");
    if (!path) return result;
    for (uint32_t i = 0; i < count; ++i) {
        const auto& range = ranges[i];
        if (range.memory != memory || range.offset > base || range.size < size ||
            base - range.offset > range.size - size) continue;
        auto it = mapped.find(memory);
        if (it == mapped.end()) continue;
        const auto& m = it->second;
        if (m.offset > base || m.size < size || base - m.offset > m.size - size) continue;
        if (auto *f = std::fopen(path, written ? "ab" : "wb")) {
            if (std::fwrite(m.bytes + (base - m.offset),1,size,f) == size) ++written;
            std::fclose(f);
        }
    }
    return result;
}
VkResult QueueWaitIdle(VkQueue q) {
    auto result = nextQueueWaitIdle(q);
    const char *path = std::getenv("MTK_CHECK_RAW");
    if (result != VK_SUCCESS || !path || size == 4096) return result;
    // Count every completed wait, including acceleration structure setup.
    const unsigned index = waits++;
    if (!memory || index < skipWaits || !stride || (index - skipWaits) % stride) return result;
    void *ptr = nullptr;
    auto it = mapped.find(memory);
    if (it != mapped.end()) {
        auto s = it->second;
        if (s.offset <= base && s.size >= size && base - s.offset <= s.size - size)
            ptr = s.bytes + (base - s.offset);
    } else if (nextMapMemory(device,memory,base,size,0,&ptr) != VK_SUCCESS) {
        return result;
    }
    if (ptr) {
        // Never truncate additional observations to the requested count.
        // The caller rejects any extra or missing frames by total byte length.
        if (auto *f = std::fopen(path, frameCount > 1 && written ? "ab" : "wb")) {
            if (std::fwrite(ptr,1,size,f) == size) ++written;
            std::fclose(f);
        }
        if (it == mapped.end()) nextUnmapMemory(device,memory);
    }
    return result;
}
PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction next) {
#define HOOK(fn) if (!std::strcmp(name, "vk" #fn)) return reinterpret_cast<PFN_vkVoidFunction>(fn);
    HOOKS(HOOK)
#undef HOOK
    return next;
}
PFN_vkVoidFunction getDevice(VkDevice d, const char *n) {
    if (!std::strcmp(n,"vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(getDevice);
    return d ? intercept(n,gd(d,n)) : nullptr;
}
PFN_vkVoidFunction getInstance(VkInstance h, const char *n) {
    if (!std::strcmp(n,"vkGetInstanceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(getInstance);
    if (!std::strcmp(n,"vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(getDevice);
    if (!std::strcmp(n,"vkCreateInstance")) return reinterpret_cast<PFN_vkVoidFunction>(createInstance);
    if (!std::strcmp(n,"vkCreateDevice")) return reinterpret_cast<PFN_vkVoidFunction>(createDevice);
    return h ? intercept(n,gi(h,n)) : nullptr;
}
PFN_vkVoidFunction getPhysical(VkInstance h, const char *n) { return gp ? gp(h,n) : nullptr; }
} // namespace

extern "C" VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *i) {
    if (!i || i->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    i->loaderLayerInterfaceVersion = 2;
    i->pfnGetInstanceProcAddr = getInstance;
    i->pfnGetDeviceProcAddr = getDevice;
    i->pfnGetPhysicalDeviceProcAddr = getPhysical;
    return VK_SUCCESS;
}
