// Test helper for single-device, single-threaded dEQP ray_query playback.
// The plan supplies captured address identities and object creation order.
// Every updated word must match a live, previously queried AS address.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>
#include <vector>

namespace {
VkInstance instance;
PFN_vkGetInstanceProcAddr getInstance;
PFN_vkGetDeviceProcAddr getDevice;
PFN_GetPhysicalDeviceProcAddr getPhysical;
PFN_vkCreateAccelerationStructureKHR createAS;
PFN_vkDestroyAccelerationStructureKHR destroyAS;
PFN_vkDestroyDevice destroyDevice;
PFN_vkGetAccelerationStructureDeviceAddressKHR addressAS;
PFN_vkCmdUpdateBuffer updateBuffer;
std::unordered_map<VkAccelerationStructureKHR, uint64_t> original;
std::unordered_map<uint64_t, VkDeviceAddress> live;
FILE *plan;
unsigned created, updates;
uint64_t words;

[[noreturn]] void fail(const char *why) {
    std::fprintf(stderr, "AS relocation failed: %s (created %u, updates %u)\n", why, created, updates);
    std::exit(3);
}

template<class T> T *link(const void *ptr, VkStructureType tag) {
    for (auto *p = static_cast<T *>(const_cast<void *>(ptr)); p; p = static_cast<T *>(const_cast<void *>(p->pNext)))
        if (p->sType == tag && p->function == VK_LAYER_LINK_INFO) return p;
    return nullptr;
}

VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *a, VkInstance *out) {
    auto *chain = link<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!chain || !chain->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = chain->u.pLayerInfo;
    getInstance = layer->pfnNextGetInstanceProcAddr;
    getPhysical = layer->pfnNextGetPhysicalDeviceProcAddr;
    chain->u.pLayerInfo = layer->pNext;
    auto create = reinterpret_cast<PFN_vkCreateInstance>(getInstance(nullptr, "vkCreateInstance"));
    auto r = create(info, a, out);
    if (r == VK_SUCCESS) instance = *out;
    return r;
}

VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                      const VkAllocationCallbacks *a, VkDevice *out) {
    auto *chain = link<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!chain || !chain->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = chain->u.pLayerInfo;
    getDevice = layer->pfnNextGetDeviceProcAddr;
    auto create = reinterpret_cast<PFN_vkCreateDevice>(layer->pfnNextGetInstanceProcAddr(instance, "vkCreateDevice"));
    chain->u.pLayerInfo = layer->pNext;
    auto r = create(gpu, info, a, out);
    if (r != VK_SUCCESS) return r;
    const char *path = std::getenv("MTK_AS_PLAN");
    if (!path || plan || !(plan = std::fopen(path,"r"))) fail("missing plan or multiple devices");
    createAS = reinterpret_cast<PFN_vkCreateAccelerationStructureKHR>(getDevice(*out, "vkCreateAccelerationStructureKHR"));
    destroyAS = reinterpret_cast<PFN_vkDestroyAccelerationStructureKHR>(getDevice(*out, "vkDestroyAccelerationStructureKHR"));
    destroyDevice = reinterpret_cast<PFN_vkDestroyDevice>(getDevice(*out, "vkDestroyDevice"));
    addressAS = reinterpret_cast<PFN_vkGetAccelerationStructureDeviceAddressKHR>(
        getDevice(*out, "vkGetAccelerationStructureDeviceAddressKHR"));
    updateBuffer = reinterpret_cast<PFN_vkCmdUpdateBuffer>(getDevice(*out, "vkCmdUpdateBuffer"));
    if (!createAS || !destroyAS || !addressAS || !updateBuffer || !destroyDevice) fail("missing AS commands");
    return r;
}

void finish(VkDevice dev, const VkAllocationCallbacks *a) {
    char leftover;
    if (std::fscanf(plan, " %c", &leftover) != EOF || std::ferror(plan))
        fail("unconsumed plan");
    std::fclose(plan);
    std::fprintf(stderr, "AS relocation complete: %u creates, %u updates, %" PRIu64 " words\n", created, updates, words);
    destroyDevice(dev, a);
}

VkResult createStructure(VkDevice dev, const VkAccelerationStructureCreateInfoKHR *info,
                         const VkAllocationCallbacks *a, VkAccelerationStructureKHR *out) {
    uint64_t size, address;
    unsigned kind;
    if (std::fscanf(plan, "%" SCNu64 " %u %" SCNu64, &size, &kind, &address) != 3 ||
        size != info->size || kind != unsigned(info->type)) fail("different AS creation order");
    auto r = createAS(dev, info, a, out);
    if (r != VK_SUCCESS) fail("AS creation");
    ++created;
    if (address) {
        VkAccelerationStructureDeviceAddressInfoKHR q{};
        q.sType = VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_DEVICE_ADDRESS_INFO_KHR;
        q.accelerationStructure = *out;
        auto current = addressAS(dev, &q);
        if (!current || !original.emplace(*out, address).second || !live.emplace(address,current).second)
            fail("invalid or ambiguous AS address");
    }
    return r;
}

void destroyStructure(VkDevice dev, VkAccelerationStructureKHR object, const VkAllocationCallbacks *a) {
    auto it = original.find(object);
    if (it != original.end()) {
        live.erase(it->second);
        original.erase(it);
    }
    destroyAS(dev, object, a);
}

void update(VkCommandBuffer cb, VkBuffer dst, VkDeviceSize offset, VkDeviceSize size, const void *data) {
    if (!data || !size || size > 65536 || size % 8) fail("expected packed AS address words");
    std::vector<uint64_t> copy(size/8);
    std::memcpy(copy.data(), data, size);
    for (auto &address : copy) {
        auto it = live.find(address);
        if (it == live.end()) fail("no corresponding live AS address");
        address = it->second;
    }
    ++updates;
    words += copy.size();
    updateBuffer(cb, dst, offset, size, copy.data());
}

PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction next) {
    if (!next) return nullptr;
    if (!std::strcmp(name,"vkDestroyDevice")) return reinterpret_cast<PFN_vkVoidFunction>(finish);
    if (!std::strcmp(name,"vkCreateAccelerationStructureKHR")) return reinterpret_cast<PFN_vkVoidFunction>(createStructure);
    if (!std::strcmp(name,"vkDestroyAccelerationStructureKHR")) return reinterpret_cast<PFN_vkVoidFunction>(destroyStructure);
    if (!std::strcmp(name,"vkCmdUpdateBuffer")) return reinterpret_cast<PFN_vkVoidFunction>(update);
    return next;
}
PFN_vkVoidFunction gd(VkDevice dev, const char *name) {
    if (!std::strcmp(name,"vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(gd);
    return dev ? intercept(name,getDevice(dev,name)) : nullptr;
}
PFN_vkVoidFunction gi(VkInstance inst, const char *name) {
    if (!std::strcmp(name,"vkGetInstanceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(gi);
    if (!std::strcmp(name,"vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(gd);
    if (!std::strcmp(name,"vkCreateInstance")) return reinterpret_cast<PFN_vkVoidFunction>(createInstance);
    if (!std::strcmp(name,"vkCreateDevice")) return reinterpret_cast<PFN_vkVoidFunction>(createDevice);
    return inst ? intercept(name,getInstance(inst,name)) : nullptr;
}
PFN_vkVoidFunction gp(VkInstance inst, const char *name) {
    return getPhysical ? getPhysical(inst,name) : nullptr;
}
} // namespace

extern "C" VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *i) {
    if (!i || i->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    i->loaderLayerInterfaceVersion = 2;
    i->pfnGetInstanceProcAddr = gi;
    i->pfnGetDeviceProcAddr = gd;
    i->pfnGetPhysicalDeviceProcAddr = gp;
    return VK_SUCCESS;
}
