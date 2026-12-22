// Test-only observer for single-threaded CTS workloads on Linux x86-64 lavapipe.
// Serialize each host invalidation as uint64 length followed by the bytes
// visible immediately after successful vkInvalidateMappedMemoryRanges.
// Optional Amber mode reads all coherent mappings, in map order, once
// the fence for a draw or compute submission has signalled on lavapipe.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>
#include <vector>
#include <sys/mman.h>
#include <unistd.h>
#ifdef MTK_CS_AMBER
#include <algorithm>
#endif

namespace {
VkInstance instance;
VkDevice device;
PFN_vkGetInstanceProcAddr gi;
PFN_vkGetDeviceProcAddr gd;
PFN_GetPhysicalDeviceProcAddr gp;
#ifdef MTK_CS_AMBER
#define AMBER(F) F(CmdDraw) F(CmdDrawIndexed) F(CmdDispatch) F(QueueSubmit) F(WaitForFences)
std::vector<VkDeviceMemory> active;
VkCommandBuffer submittedWork;
VkFence pending;
#else
#define AMBER(F)
#endif
#define HOOKS(F) AMBER(F) F(AllocateMemory) F(FreeMemory) F(MapMemory) F(UnmapMemory) F(InvalidateMappedMemoryRanges)
#define BDA(F) F(CreateBuffer) F(DestroyBuffer) F(BindBufferMemory) F(GetBufferDeviceAddress) F(DestroyDevice)
#define NEXT(name) PFN_vk##name next##name;
HOOKS(NEXT)
BDA(NEXT)
NEXT(CmdCopyImageToBuffer)
#undef NEXT
#include "bda_observer.hpp"
struct Mapping { char *bytes; VkDeviceSize offset, size; };
std::unordered_map<VkDeviceMemory, Mapping> mapped;
std::unordered_map<VkDeviceMemory, VkDeviceSize> allocations;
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
    VkDeviceCreateInfo cfg = *info;
    std::vector<const char *> extensions;
    if (bdaPlacement()) enableBdaHost(gpu, cfg, extensions);
    auto result = create(gpu, &cfg, alloc, out);
    if (result == VK_SUCCESS) {
        device = *out;
#define RESOLVE(name) next##name = reinterpret_cast<PFN_vk##name>(gd(device,"vk" #name));
        HOOKS(RESOLVE)
        if (std::getenv("MTK_CS_DESCRIPTOR_COPIES")) {
            RESOLVE(CmdCopyImageToBuffer)
        }
        if (bdaPlacement()) {
            BDA(RESOLVE)
            resolveBdaHost(device);
        }
#undef RESOLVE
    }
    return result;
}

VkResult AllocateMemory(VkDevice dev, const VkMemoryAllocateInfo *info, const VkAllocationCallbacks *a, VkDeviceMemory *out) {
    auto result = bdaPlacement() ? allocateBdaHost(dev, info, a, out)
                                 : nextAllocateMemory(dev, info, a, out);
    if (result == VK_SUCCESS) allocations[*out] = info->allocationSize;
    return result;
}
void FreeMemory(VkDevice dev, VkDeviceMemory mem, const VkAllocationCallbacks *a) {
    mapped.erase(mem);
    allocations.erase(mem);
    nextFreeMemory(dev, mem, a);
    if (bdaPlacement()) freeBdaHost(mem);
}
VkResult MapMemory(VkDevice dev,VkDeviceMemory m,VkDeviceSize offset,VkDeviceSize n,VkMemoryMapFlags flags,void **out) {
    auto result = nextMapMemory(dev,m,offset,n,flags,out);
    if (result == VK_SUCCESS) {
        if (n == VK_WHOLE_SIZE && allocations.count(m) && allocations[m] >= offset) n = allocations[m] - offset;
        mapped[m] = {static_cast<char *>(*out),offset,n};
#ifdef MTK_CS_AMBER
        active.push_back(m);
#endif
    }
    return result;
}
void fail() {
    std::fprintf(stderr, "MTK CS observer invalid range or write failure\n");
    std::exit(3);
}
// The random descriptor CTS copies its 8x8 result and a variable number of
// 1x1 R32_SINT images. VK_WHOLE_SIZE invalidations alone cannot identify
// the copied pixels. Keep a buffered log per layer load, in command order.
struct DescriptorCopies {
    FILE *out = nullptr;
    ~DescriptorCopies() {
        if (out && std::fclose(out)) {
            std::fprintf(stderr, "MTK CS observer could not close descriptor copy log\n");
            std::_Exit(3);
        }
    }
} copies;

void CmdCopyImageToBuffer(VkCommandBuffer cb, VkImage image, VkImageLayout layout, VkBuffer buffer,
                          uint32_t count, const VkBufferImageCopy *regions) {
    if (!nextCmdCopyImageToBuffer || !count || !regions) fail();
    if (!copies.out) {
        const char *path = std::getenv("MTK_CS_DESCRIPTOR_COPIES");
        if (!path || !(copies.out = std::fopen(path, "a"))) fail();
    }
    for (uint32_t i = 0; i < count; ++i) {
        const auto &r = regions[i];
        const auto &e = r.imageExtent;
        const auto &s = r.imageSubresource;
        if (e.width != e.height || (e.width != 8 && e.width != 1) || e.depth != 1 ||
            s.aspectMask != VK_IMAGE_ASPECT_COLOR_BIT || s.mipLevel || s.baseArrayLayer || s.layerCount != 1 ||
            r.imageOffset.x || r.imageOffset.y || r.imageOffset.z || r.bufferOffset % 4 ||
            (r.bufferRowLength && r.bufferRowLength != e.width) ||
            (r.bufferImageHeight && r.bufferImageHeight != e.height)) {
            std::fprintf(stderr, "MTK CS observer unexpected descriptor image copy\n");
            fail();
        }
        if (std::fprintf(copies.out, "%u %u %llu\n", e.width, e.height,
                         static_cast<unsigned long long>(r.bufferOffset)) <= 0) fail();
    }
    nextCmdCopyImageToBuffer(cb, image, layout, buffer, count, regions);
}
void observe(uint32_t count, const VkMappedMemoryRange *ranges) {
    if (copies.out && std::fflush(copies.out)) fail();
    const char *path = std::getenv("MTK_CS_READBACK");
    if (!path) return;
    // dEQP flushes its case heading before running each test. When writing
    // a regular log, these positions map variable-count reads back to QPA.
    if (const char *index = std::getenv("MTK_CS_OFFSETS")) {
        auto *out = std::fopen(index, "a");
        auto pos = std::ftell(stdout);
        if (!out || pos < 0 || std::fprintf(out, "%ld %u\n", pos, count) <= 0 || std::fclose(out)) fail();
    }
    auto *f = std::fopen(path, "ab");
    if (!f) fail();
    for (uint32_t i = 0; i < count; ++i) {
        const auto &r = ranges[i];
        auto it = mapped.find(r.memory);
        if (it == mapped.end() || r.offset < it->second.offset) fail();
        auto m = it->second;
        auto delta = r.offset - m.offset;
        if (delta > m.size) fail();
        auto bytes = r.size == VK_WHOLE_SIZE ? m.size - delta : r.size;
        // use_after_copy can read two full 1024x1024 RGBA32F layers at once.
        constexpr VkDeviceSize maxRead = 1024u * 1024u * 2u * 16u;
        if (!bytes || bytes > m.size - delta || bytes > maxRead) fail();
        if (std::fwrite(&bytes, 1, 8, f) != 8 || std::fwrite(m.bytes + delta, 1, bytes, f) != bytes) fail();
    }
    if (std::fclose(f)) fail();
}
void UnmapMemory(VkDevice dev, VkDeviceMemory m) {
#ifdef MTK_CS_AMBER
    auto entry = std::find(active.begin(),active.end(),m);
    if (entry == active.end()) fail();
    active.erase(entry);
#endif
    mapped.erase(m);
    nextUnmapMemory(dev,m);
}
VkResult InvalidateMappedMemoryRanges(VkDevice dev, uint32_t count, const VkMappedMemoryRange *ranges) {
    auto result = nextInvalidateMappedMemoryRanges(dev, count, ranges);
#ifndef MTK_CS_AMBER
    if (result == VK_SUCCESS) observe(count, ranges);
#endif
    return result;
}
#ifdef MTK_CS_AMBER
// The stock Amber tests use one outstanding submission, followed by an
// explicit wait on its fence. Refuse to guess at overlapping workloads.
void recordWork(VkCommandBuffer cb) {
    if (pending || (submittedWork && submittedWork != cb)) fail();
    submittedWork = cb;
}
void CmdDraw(VkCommandBuffer cb, uint32_t count, uint32_t instances, uint32_t first, uint32_t start) {
    recordWork(cb);
    nextCmdDraw(cb,count,instances,first,start);
}
void CmdDrawIndexed(VkCommandBuffer cb, uint32_t count, uint32_t instances, uint32_t first, int32_t base, uint32_t start) {
    recordWork(cb);
    nextCmdDrawIndexed(cb,count,instances,first,base,start);
}
void CmdDispatch(VkCommandBuffer cb, uint32_t x, uint32_t y, uint32_t z) {
    recordWork(cb);
    nextCmdDispatch(cb,x,y,z);
}
VkResult QueueSubmit(VkQueue queue, uint32_t n, const VkSubmitInfo *info, VkFence fence) {
    auto result = nextQueueSubmit(queue,n,info,fence);
    if (submittedWork && result == VK_SUCCESS) {
        if (!fence || n != 1 || info->commandBufferCount != 1 ||
            info->pCommandBuffers[0] != submittedWork) fail();
        pending = fence;
        submittedWork = VK_NULL_HANDLE;
    }
    return result;
}
VkResult WaitForFences(VkDevice dev, uint32_t count, const VkFence *fences, VkBool32 all, uint64_t timeout) {
    auto result = nextWaitForFences(dev,count,fences,all,timeout);
    if (pending && result == VK_SUCCESS) {
        if (count != 1 || fences[0] != pending) fail();
        pending = VK_NULL_HANDLE;
        std::vector<VkMappedMemoryRange> ranges;
        for (auto m : active) {
            auto i = mapped.find(m);
            if (i == mapped.end()) fail();
            ranges.push_back({VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, nullptr, m,
                              i->second.offset, i->second.size});
        }
        if (!ranges.empty()) observe(ranges.size(), ranges.data());
    }
    return result;
}
#endif
PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction next) {
#define HOOK(fn) if (!std::strcmp(name, "vk" #fn)) return reinterpret_cast<PFN_vkVoidFunction>(fn);
    HOOKS(HOOK)
    if (next && !std::strcmp(name, "vkCmdCopyImageToBuffer") && std::getenv("MTK_CS_DESCRIPTOR_COPIES"))
        return reinterpret_cast<PFN_vkVoidFunction>(CmdCopyImageToBuffer);
    if (bdaPlacement() && next) {
        BDA(HOOK)
    }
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
