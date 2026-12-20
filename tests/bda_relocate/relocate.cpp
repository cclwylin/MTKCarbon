// Test-only helper for the single-buffer dEQP BDA workload on lavapipe.
// A plan identifies 64-bit slots within each incoming host flush. Only the
// address base changes. No bytes are inserted into outputs or commands.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <unordered_map>

namespace {
VkInstance instance;
PFN_vkGetInstanceProcAddr gi;
PFN_vkGetDeviceProcAddr gd;
PFN_GetPhysicalDeviceProcAddr gp;
#define HOOKS(F) F(MapMemory) F(UnmapMemory) F(BindBufferMemory) F(GetBufferDeviceAddress) \
                 F(FlushMappedMemoryRanges) F(DestroyBuffer) F(DestroyDevice)
#define DECLARE(name) PFN_vk##name next##name;
HOOKS(DECLARE)
#undef DECLARE

struct Mapping {
    unsigned char *data;
    VkDeviceSize size;
};
std::unordered_map<VkDeviceMemory, Mapping> maps;
std::unordered_map<VkBuffer, VkDeviceMemory> bound;
VkBuffer buffer;
VkDeviceAddress current;
FILE *plan;
unsigned updates, words;

[[noreturn]] void fail(const char *why) {
    std::fprintf(stderr, "MTK BDA relocation stopped: %s\n", why);
    std::exit(3);
}

template<class T> T *findLink(const void *ptr, VkStructureType tag) {
    for (auto *p = static_cast<T *>(const_cast<void *>(ptr)); p;
         p = static_cast<T *>(const_cast<void *>(p->pNext))) {
        if (p->sType == tag && p->function == VK_LAYER_LINK_INFO) return p;
    }
    return nullptr;
}

VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *alloc, VkInstance *out) {
    auto *link = findLink<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    gi = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    gp = link->u.pLayerInfo->pfnNextGetPhysicalDeviceProcAddr;
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;
    auto create = reinterpret_cast<PFN_vkCreateInstance>(gi(nullptr, "vkCreateInstance"));
    auto r = create(info, alloc, out);
    if (r == VK_SUCCESS) instance = *out;
    return r;
}

VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                      const VkAllocationCallbacks *alloc, VkDevice *out) {
    auto *link = findLink<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    gd = layer->pfnNextGetDeviceProcAddr;
    auto create = reinterpret_cast<PFN_vkCreateDevice>(layer->pfnNextGetInstanceProcAddr(instance, "vkCreateDevice"));
    link->u.pLayerInfo = layer->pNext;
    auto r = create(gpu, info, alloc, out);
    if (r != VK_SUCCESS) return r;
    const auto *path = std::getenv("MTK_BDA_PLAN");
    if (!path || plan || !(plan = std::fopen(path, "r"))) fail("missing plan or multiple devices");
#define RESOLVE(name) next##name = reinterpret_cast<PFN_vk##name>(gd(*out, "vk" #name)); \
                      if (!next##name) fail("missing vk" #name);
    HOOKS(RESOLVE)
#undef RESOLVE
    return r;
}

VkResult MapMemory(VkDevice dev, VkDeviceMemory mem, VkDeviceSize offset, VkDeviceSize size,
                   VkMemoryMapFlags flags, void **out) {
    auto r = nextMapMemory(dev, mem, offset, size, flags, out);
    if (r == VK_SUCCESS && !offset && size != VK_WHOLE_SIZE)
        maps[mem] = {static_cast<unsigned char *>(*out), size};
    return r;
}
void UnmapMemory(VkDevice dev, VkDeviceMemory mem) {
    maps.erase(mem);
    nextUnmapMemory(dev, mem);
}
VkResult BindBufferMemory(VkDevice dev, VkBuffer buf, VkDeviceMemory mem, VkDeviceSize offset) {
    auto r = nextBindBufferMemory(dev, buf, mem, offset);
    if (r == VK_SUCCESS && !offset) bound[buf] = mem;
    return r;
}
void DestroyBuffer(VkDevice dev, VkBuffer buf, const VkAllocationCallbacks *alloc) {
    if (buf && buf == buffer) fail("missing upload");
    bound.erase(buf);
    nextDestroyBuffer(dev, buf, alloc);
}
VkDeviceAddress GetBufferDeviceAddress(VkDevice dev, const VkBufferDeviceAddressInfo *p) {
    auto live = nextGetBufferDeviceAddress(dev, p);
    if (!live || !bound.count(p->buffer) || (buffer && (buffer != p->buffer || live != current)))
        fail("expected one zero-offset addressable buffer");
    buffer = p->buffer;
    current = live;
    return live;
}

VkResult FlushMappedMemoryRanges(VkDevice dev, uint32_t count, const VkMappedMemoryRange *r) {
    if (!buffer) return nextFlushMappedMemoryRanges(dev, count, r);
    if (count != 1 || r->offset || r->memory != bound.at(buffer) || !maps.count(r->memory))
        fail("expected one complete mapping");
    auto mapping = maps.at(r->memory);
    uint64_t original, size, fields;
    if (std::fscanf(plan, "%" SCNu64 " %" SCNu64 " %" SCNu64, &original, &size, &fields) != 3 ||
        size != mapping.size || !original || !fields || fields > size / 8 ||
        (r->size != VK_WHOLE_SIZE && r->size != size) ||
        size > std::numeric_limits<uint64_t>::max() - original ||
        size > std::numeric_limits<uint64_t>::max() - current)
        fail("invalid plan or mapping extent");
    uint64_t end = 0;
    for (uint64_t i = 0; i < fields; ++i) {
        uint64_t slot, word;
        if (std::fscanf(plan, "%" SCNu64, &slot) != 1 || slot < end || slot % 8 || slot > size - 8)
            fail("invalid pointer slot");
        end = slot + 8;
        std::memcpy(&word, mapping.data + slot, 8);
        if (word < original || word - original >= size) fail("stale plan or mismatched pointer");
        auto translated = current + (word - original);
        std::memcpy(mapping.data + slot, &translated, 8);
        ++words;
    }
    buffer = VK_NULL_HANDLE;
    ++updates;
    return nextFlushMappedMemoryRanges(dev, count, r);
}
void DestroyDevice(VkDevice dev, const VkAllocationCallbacks *alloc) {
    char extra;
    if (!updates || buffer || std::fscanf(plan, " %c", &extra) != EOF || std::ferror(plan))
        fail("incomplete relocation");
    std::fclose(plan);
    std::fprintf(stderr, "MTK BDA relocated %u pointers in %u uploads\n", words, updates);
    nextDestroyDevice(dev, alloc);
}

PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction next) {
    if (!next) return nullptr;
#define HOOK(fn) if (!std::strcmp(name, "vk" #fn)) return reinterpret_cast<PFN_vkVoidFunction>(fn);
    HOOKS(HOOK)
#undef HOOK
    return next;
}
PFN_vkVoidFunction getDevice(VkDevice d, const char *name) {
    if (!std::strcmp(name,"vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(getDevice);
    return d ? intercept(name,gd(d,name)) : nullptr;
}
PFN_vkVoidFunction getInstance(VkInstance h, const char *name) {
    if (!std::strcmp(name,"vkGetInstanceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(getInstance);
    if (!std::strcmp(name,"vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(getDevice);
    if (!std::strcmp(name,"vkCreateInstance")) return reinterpret_cast<PFN_vkVoidFunction>(createInstance);
    if (!std::strcmp(name,"vkCreateDevice")) return reinterpret_cast<PFN_vkVoidFunction>(createDevice);
    return h ? intercept(name,gi(h,name)) : nullptr;
}
PFN_vkVoidFunction getPhysical(VkInstance h, const char *name) { return gp ? gp(h,name) : nullptr; }
} // namespace

extern "C" VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *i) {
    if (!i || i->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    i->loaderLayerInterfaceVersion = 2;
    i->pfnGetInstanceProcAddr = getInstance;
    i->pfnGetDeviceProcAddr = getDevice;
    i->pfnGetPhysicalDeviceProcAddr = getPhysical;
    return VK_SUCCESS;
}
