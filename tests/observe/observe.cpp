// Test only. One Vulkan instance/device and a single small writer-generated
// buffer on Mesa lavapipe. Inspect the bytes at destruction, after queue idle.
// No dependency on the recorder, trace parser, or software replay results.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>

namespace {
PFN_vkGetInstanceProcAddr getInstance;
PFN_GetPhysicalDeviceProcAddr getPhysical;
VkInstance instance;
PFN_vkGetDeviceProcAddr getDevice;
PFN_vkCreateBuffer createBuffer;
PFN_vkBindBufferMemory bindMemory;
PFN_vkDestroyBuffer destroyBuffer;
PFN_vkMapMemory mapMemory;
PFN_vkUnmapMemory unmapMemory;
std::mutex mutex;
VkBuffer target;
VkDeviceMemory allocation;
VkDeviceSize length;

template<typename T>
T *linkInfo(const void *next, VkStructureType type) {
    auto *p = static_cast<const VkBaseInStructure *>(next);
    for (; p; p = p->pNext) {
        if (p->sType != type) continue;
        auto *link = reinterpret_cast<T *>(const_cast<VkBaseInStructure *>(p));
        if (link->function == VK_LAYER_LINK_INFO && link->u.pLayerInfo) return link;
    }
    return nullptr;
}

VkResult onInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *a, VkInstance *out) {
    auto *link = linkInfo<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!link) return VK_ERROR_INITIALIZATION_FAILED;
    getInstance = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    getPhysical = link->u.pLayerInfo->pfnNextGetPhysicalDeviceProcAddr;
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;
    auto create = reinterpret_cast<PFN_vkCreateInstance>(getInstance(nullptr, "vkCreateInstance"));
    VkResult r = create(info, a, out);
    if (r == VK_SUCCESS) instance = *out;
    return r;
}

VkResult onDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                  const VkAllocationCallbacks *a, VkDevice *out) {
    auto *link = linkInfo<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!link) return VK_ERROR_INITIALIZATION_FAILED;
    getDevice = link->u.pLayerInfo->pfnNextGetDeviceProcAddr;
    auto create = reinterpret_cast<PFN_vkCreateDevice>(
        link->u.pLayerInfo->pfnNextGetInstanceProcAddr(instance, "vkCreateDevice"));
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;
    VkResult r = create(gpu, info, a, out);
    if (r == VK_SUCCESS) {
        createBuffer = reinterpret_cast<PFN_vkCreateBuffer>(getDevice(*out, "vkCreateBuffer"));
        bindMemory = reinterpret_cast<PFN_vkBindBufferMemory>(getDevice(*out, "vkBindBufferMemory"));
        destroyBuffer = reinterpret_cast<PFN_vkDestroyBuffer>(getDevice(*out, "vkDestroyBuffer"));
        mapMemory = reinterpret_cast<PFN_vkMapMemory>(getDevice(*out, "vkMapMemory"));
        unmapMemory = reinterpret_cast<PFN_vkUnmapMemory>(getDevice(*out, "vkUnmapMemory"));
    }
    return r;
}

VkResult onCreate(VkDevice d, const VkBufferCreateInfo *info, const VkAllocationCallbacks *a,
                  VkBuffer *out) {
    VkResult r = createBuffer(d, info, a, out);
    const char *size = std::getenv("PVRC_OBSERVE_SIZE");
    if (r == VK_SUCCESS && size && info->size <= 65536 && info->size == std::strtoull(size, nullptr, 10)) {
        std::lock_guard lock(mutex);
        target = *out;
        length = info->size;
        allocation = VK_NULL_HANDLE;
    }
    return r;
}

VkResult onBind(VkDevice d, VkBuffer buf, VkDeviceMemory mem, VkDeviceSize off) {
    VkResult r = bindMemory(d, buf, mem, off);
    std::lock_guard lock(mutex);
    if (r == VK_SUCCESS && buf == target && off == 0) allocation = mem;
    return r;
}

void onDestroy(VkDevice d, VkBuffer buf, const VkAllocationCallbacks *a) {
    const char *path = std::getenv("PVRC_OBSERVE");
    VkDeviceMemory mem = VK_NULL_HANDLE;
    VkDeviceSize bytes = 0;
    {
        std::lock_guard lock(mutex);
        if (buf && buf == target) {
            mem = allocation;
            bytes = length;
            target = VK_NULL_HANDLE;
        }
    }
    if (path && mem) {
        void *data = nullptr;
        if (mapMemory(d, mem, 0, bytes, 0, &data) == VK_SUCCESS) {
            FILE *file = std::fopen(path, "wbx");
            bool ok = file && std::fwrite(data, 1, bytes, file) == bytes;
            if (file && std::fclose(file)) ok = false;
            if (!ok) std::fprintf(stderr, "PVRC observer cannot create %s\n", path);
            unmapMemory(d, mem);
        } else {
            std::fprintf(stderr, "PVRC observer could not map the result\n");
        }
    }
    destroyBuffer(d, buf, a);
}

PFN_vkVoidFunction hooks(const char *name) {
    if (!std::strcmp(name, "vkCreateBuffer")) return PFN_vkVoidFunction(onCreate);
    if (!std::strcmp(name, "vkBindBufferMemory")) return PFN_vkVoidFunction(onBind);
    if (!std::strcmp(name, "vkDestroyBuffer")) return PFN_vkVoidFunction(onDestroy);
    return nullptr;
}

PFN_vkVoidFunction deviceProc(VkDevice d, const char *name) {
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return PFN_vkVoidFunction(deviceProc);
    if (auto function = hooks(name)) return function;
    return getDevice(d, name);
}

PFN_vkVoidFunction instanceProc(VkInstance i, const char *name) {
    if (!std::strcmp(name, "vkGetInstanceProcAddr")) return PFN_vkVoidFunction(instanceProc);
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return PFN_vkVoidFunction(deviceProc);
    if (!std::strcmp(name, "vkCreateInstance")) return PFN_vkVoidFunction(onInstance);
    if (!i) return nullptr;
    if (!std::strcmp(name, "vkCreateDevice")) return PFN_vkVoidFunction(onDevice);
    if (auto function = hooks(name)) return function;
    return getInstance(i, name);
}

PFN_vkVoidFunction physicalProc(VkInstance i, const char *name) {
    return getPhysical ? getPhysical(i, name) : nullptr;
}
} // namespace

extern "C" VKAPI_ATTR VkResult VKAPI_CALL
vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *info) {
    if (!info || info->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    info->loaderLayerInterfaceVersion = 2;
    info->pfnGetInstanceProcAddr = instanceProc;
    info->pfnGetDeviceProcAddr = deviceProc;
    info->pfnGetPhysicalDeviceProcAddr = physicalProc;
    return VK_SUCCESS;
}
