// Test only. This single-instance, single-device observer targets renderheadless
// on host-coherent Mesa lavapipe. The application waits for GPU completion
// before mapping its 1024x1024 transfer destination for host reads.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>

namespace {
VkInstance instance;
VkDevice device;
PFN_vkGetInstanceProcAddr gi;
PFN_vkGetDeviceProcAddr gd;
PFN_GetPhysicalDeviceProcAddr gp;
#define HOOKS(F) F(CreateImage) F(BindImageMemory) F(CreateBuffer) F(BindBufferMemory) F(MapMemory)
#define NEXT(name) PFN_vk##name next##name;
HOOKS(NEXT)
#undef NEXT
PFN_vkGetImageSubresourceLayout getLayout;
constexpr VkDeviceSize height = 1024, rowBytes = 4 * 1024;
VkBuffer targetBuffer;
VkImage targetImage;
VkDeviceMemory memory;
VkDeviceSize start, pitch;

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
#define RESOLVE(name) next##name = reinterpret_cast<PFN_vk##name>(gd(device,"vk" #name));
        HOOKS(RESOLVE)
#undef RESOLVE
        getLayout = reinterpret_cast<PFN_vkGetImageSubresourceLayout>(
            gd(device, "vkGetImageSubresourceLayout"));
    }
    return result;
}

// The upstream program copies into a linear image with driver-specific pitch.
VkResult CreateImage(VkDevice d, const VkImageCreateInfo *i, const VkAllocationCallbacks *a, VkImage *out) {
    auto result = nextCreateImage(d, i, a, out);
    if (result == VK_SUCCESS && i->imageType == VK_IMAGE_TYPE_2D &&
        i->extent.width == 1024 && i->extent.height == height && i->extent.depth == 1 &&
        i->format == VK_FORMAT_R8G8B8A8_UNORM && i->tiling == VK_IMAGE_TILING_LINEAR &&
        i->mipLevels == 1 && i->arrayLayers == 1 && (i->usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT)) {
        targetImage = *out;
    }
    return result;
}

VkResult BindImageMemory(VkDevice d, VkImage image, VkDeviceMemory m, VkDeviceSize offset) {
    auto result = nextBindImageMemory(d, image, m, offset);
    if (result == VK_SUCCESS && image == targetImage) {
        VkImageSubresource sub{VK_IMAGE_ASPECT_COLOR_BIT, 0, 0};
        VkSubresourceLayout layout{};
        getLayout(d, image, &sub, &layout);
        memory = m;
        start = offset + layout.offset;
        pitch = layout.rowPitch;
    }
    return result;
}

// The independent writer uses a tightly packed vkCmdCopyImageToBuffer.
VkResult CreateBuffer(VkDevice d, const VkBufferCreateInfo *i, const VkAllocationCallbacks *a,
                      VkBuffer *out) {
    auto result = nextCreateBuffer(d, i, a, out);
    if (result == VK_SUCCESS && i->size == height * rowBytes &&
        (i->usage & VK_BUFFER_USAGE_TRANSFER_DST_BIT)) targetBuffer = *out;
    return result;
}

VkResult BindBufferMemory(VkDevice d, VkBuffer b, VkDeviceMemory m, VkDeviceSize offset) {
    auto result = nextBindBufferMemory(d, b, m, offset);
    if (result == VK_SUCCESS && b == targetBuffer) {
        memory = m;
        start = offset;
        pitch = rowBytes;
    }
    return result;
}

VkResult MapMemory(VkDevice d, VkDeviceMemory m, VkDeviceSize offset, VkDeviceSize size,
                   VkMemoryMapFlags flags, void **out) {
    auto result = nextMapMemory(d, m, offset, size, flags, out);
    const char *path = std::getenv("MTK_RENDER_RAW");
    if (result != VK_SUCCESS || !path || m != memory || offset > start ||
        pitch < rowBytes || pitch > (1u << 20)) return result;
    const auto skip = start - offset;
    if (skip > size || size - skip < (height - 1) * pitch + rowBytes) return result;
    const auto *pixels = static_cast<const uint8_t *>(*out) + skip;
    auto *file = std::fopen(path, "wbx");
    bool ok = file != nullptr;
    for (uint32_t y = 0; ok && y < height; ++y)
        ok = std::fwrite(pixels + y * pitch, 1, rowBytes, file) == rowBytes;
    if (file && std::fclose(file)) ok = false;
    if (!ok) std::fprintf(stderr, "MTK render observer failed to create %s\n", path);
    return result;
}

PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction next) {
    if (!next) return nullptr;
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
