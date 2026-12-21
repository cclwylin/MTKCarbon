// Linux test layer for one instance/device, a single queue family, and the
// first swapchain present (or MTK_RGBA_FRAMES consecutive presents).
// MTK_RGBA_LAST_ONLY=1 reads back only the last requested present.
// The new file contains tightly packed RGBA8 frames with no header.
// Put it last in VK_INSTANCE_LAYERS so the readback
// commands stay below the recorder. MTK_RGBA must name a new output file.
// No PNG encoding, flipping, alpha replacement or color space conversion.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>

#include <algorithm>
#include <array>
#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace {
PFN_vkGetInstanceProcAddr getInstance;
PFN_vkGetDeviceProcAddr getDevice;
PFN_GetPhysicalDeviceProcAddr getPhysical;
PFN_vkSetDeviceLoaderData initDispatch;
VkInstance instance;
VkDevice device;
VkPhysicalDeviceMemoryProperties properties;
uint32_t family;
bool supported;

#ifdef MTK_CPP_REPEAT
// A standalone single-frame project records a fixed framebuffer index.
// Keep the real headless image acquired until teardown. Each ROI still
// consumes its render semaphores and reads back the newly rendered image.
VkSwapchainKHR heldSwap{};
uint32_t heldIndex{};
VkQueue presentationQueue{};
#define FRAME_HOOKS(F) F(AcquireNextImageKHR)
#else
#define FRAME_HOOKS(F)
#endif
#define HOOKS(F) FRAME_HOOKS(F) F(DestroyDevice) F(CreateSwapchainKHR) F(DestroySwapchainKHR) F(QueuePresentKHR)
#define READBACK(F) F(GetSwapchainImagesKHR) F(CreateBuffer) F(DestroyBuffer) \
    F(GetBufferMemoryRequirements) F(AllocateMemory) F(BindBufferMemory) F(FreeMemory) \
    F(MapMemory) F(UnmapMemory) F(CreateCommandPool) F(DestroyCommandPool) \
    F(AllocateCommandBuffers) F(BeginCommandBuffer) F(EndCommandBuffer) \
    F(CmdPipelineBarrier) F(CmdCopyImageToBuffer) F(QueueSubmit) \
    F(CreateFence) F(WaitForFences) F(DestroyFence)
#define DECLARE(fn) PFN_vk##fn next##fn;
HOOKS(DECLARE)
READBACK(DECLARE)
#undef DECLARE

struct Swap {
    VkExtent2D extent;
    VkFormat format;
    bool readable;
};
std::unordered_map<VkSwapchainKHR, Swap> swaps;
std::mutex state;
std::mutex presentation;
unsigned presents = 0;
VkExtent2D firstExtent{};
FILE* output = nullptr;
std::string outputPath;
bool stopped = false;

bool fail(const char* what, VkResult code = VK_ERROR_INITIALIZATION_FAILED) {
    std::fprintf(stderr, "MTK_RGBA: %s (%d)\n", what, int(code));
    return false;
}

unsigned requestedFrames() {
    const char* text = std::getenv("MTK_RGBA_FRAMES");
    if (!text) return 1;
    unsigned count = 0;
    const auto end = text + std::strlen(text);
    const auto parsed = std::from_chars(text, end, count);
    if (parsed.ec != std::errc{} || parsed.ptr != end || !count) {
        fail("invalid MTK_RGBA_FRAMES");
        return 0;
    }
    return count;
}

void stopCapture(bool complete) {
    stopped = true;
    if (!output) return;
    if (std::fclose(output) || !complete) {
        std::remove(outputPath.c_str());
        fail("incomplete frame capture");
    }
    output = nullptr;
#ifdef MTK_CPP_REPEAT
    // Each generated roi() consumes and removes a closed single-frame file.
    if (complete) {
        stopped = false;
        presents = 0;
    }
#endif
}

template<class T> T* chain(const void* next, VkStructureType type, VkLayerFunction function) {
    auto* base = static_cast<const VkBaseInStructure*>(next);
    for (; base; base = base->pNext) {
        if (base->sType != type) continue;
        auto* p = reinterpret_cast<T*>(const_cast<VkBaseInStructure*>(base));
        if (p->function == function) return p;
    }
    return nullptr;
}

VkResult createInstance(const VkInstanceCreateInfo* info, const VkAllocationCallbacks* alloc,
                        VkInstance* out) {
    auto* link = chain<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO,
                                                  VK_LAYER_LINK_INFO);
    if (!link || !link->u.pLayerInfo || instance) return VK_ERROR_INITIALIZATION_FAILED;
    auto* layer = link->u.pLayerInfo;
    getInstance = layer->pfnNextGetInstanceProcAddr;
    getPhysical = layer->pfnNextGetPhysicalDeviceProcAddr;
    link->u.pLayerInfo = layer->pNext;
    const auto create = PFN_vkCreateInstance(getInstance(nullptr, "vkCreateInstance"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    const auto result = create(info, alloc, out);
    if (result == VK_SUCCESS) instance = *out;
    return result;
}

void destroyInstance(VkInstance i, const VkAllocationCallbacks* alloc) {
    const auto destroy = PFN_vkDestroyInstance(getInstance(i, "vkDestroyInstance"));
    destroy(i, alloc);
    instance = VK_NULL_HANDLE;
}

VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo* info,
                      const VkAllocationCallbacks* alloc, VkDevice* out) {
    constexpr auto type = VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO;
    auto* link = chain<VkLayerDeviceCreateInfo>(info->pNext, type, VK_LAYER_LINK_INFO);
    auto* callback = chain<VkLayerDeviceCreateInfo>(info->pNext, type, VK_LOADER_DATA_CALLBACK);
    if (!link || !link->u.pLayerInfo || device) return VK_ERROR_INITIALIZATION_FAILED;
    initDispatch = callback ? callback->u.pfnSetDeviceLoaderData : nullptr;
    auto* layer = link->u.pLayerInfo;
    getDevice = layer->pfnNextGetDeviceProcAddr;
    const auto create = PFN_vkCreateDevice(layer->pfnNextGetInstanceProcAddr(instance, "vkCreateDevice"));
    const auto memoryInfo = PFN_vkGetPhysicalDeviceMemoryProperties(
        getInstance(instance, "vkGetPhysicalDeviceMemoryProperties"));
    if (!create || !memoryInfo) return VK_ERROR_INITIALIZATION_FAILED;
    link->u.pLayerInfo = layer->pNext;
    const auto result = create(gpu, info, alloc, out);
    if (result != VK_SUCCESS) return result;
    device = *out;
    memoryInfo(gpu, &properties);
    supported = initDispatch && info->queueCreateInfoCount == 1 && !info->pQueueCreateInfos[0].flags;
    if (supported) family = info->pQueueCreateInfos[0].queueFamilyIndex;
#define LOAD(fn) next##fn = PFN_vk##fn(getDevice(device, "vk" #fn));
    HOOKS(LOAD)
    READBACK(LOAD)
#undef LOAD
#define REQUIRE(fn) supported = supported && next##fn;
    READBACK(REQUIRE)
#undef REQUIRE
    return result;
}

void DestroyDevice(VkDevice d, const VkAllocationCallbacks* alloc) {
    if (output) stopCapture(false);
    nextDestroyDevice(d, alloc);
    swaps.clear();
    device = VK_NULL_HANDLE;
}

VkResult CreateSwapchainKHR(VkDevice d, const VkSwapchainCreateInfoKHR* info,
                            const VkAllocationCallbacks* alloc, VkSwapchainKHR* out) {
    const auto result = nextCreateSwapchainKHR(d, info, alloc, out);
    if (result == VK_SUCCESS) {
        const bool readable = info->imageArrayLayers == 1 &&
            (info->imageUsage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) &&
            !(info->flags & VK_SWAPCHAIN_CREATE_PROTECTED_BIT_KHR);
        std::lock_guard lock(state);
        swaps[*out] = {info->imageExtent, info->imageFormat, readable};
    }
    return result;
}

#ifdef MTK_CPP_REPEAT
VkResult AcquireNextImageKHR(VkDevice d, VkSwapchainKHR chain, uint64_t timeout,
                             VkSemaphore semaphore, VkFence fence, uint32_t* index) {
    std::lock_guard lock(presentation);
    if (!heldSwap) {
        const auto result = nextAcquireNextImageKHR(d, chain, timeout, semaphore, fence, index);
        if (result == VK_SUCCESS || result == VK_SUBOPTIMAL_KHR) {
            heldSwap = chain;
            heldIndex = *index;
        }
        return result;
    }
    if (chain != heldSwap || !presentationQueue || !nextQueueSubmit)
        return VK_ERROR_INITIALIZATION_FAILED;
    *index = heldIndex;
    VkSubmitInfo signal{};
    signal.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO;
    signal.signalSemaphoreCount = semaphore ? 1 : 0;
    signal.pSignalSemaphores = semaphore ? &semaphore : nullptr;
    const auto result = nextQueueSubmit(presentationQueue, 1, &signal, fence);
    presentationQueue = VK_NULL_HANDLE;
    return result;
}
#endif

void DestroySwapchainKHR(VkDevice d, VkSwapchainKHR chain, const VkAllocationCallbacks* alloc) {
    {
        std::lock_guard lock(state);
        swaps.erase(chain);
    }
#ifdef MTK_CPP_REPEAT
    if (chain == heldSwap) {
        // The project waits for device idle before destroying the swapchain.
        heldSwap = VK_NULL_HANDLE;
        presentationQueue = VK_NULL_HANDLE;
    }
#endif
    nextDestroySwapchainKHR(d, chain, alloc);
}

struct Readback {
    VkBuffer dst{};
    VkDeviceMemory mem{};
    VkCommandPool pool{};
    VkFence fence{};
    bool pending = false;

    ~Readback() {
        // If the device never completed this job, don't free in-flight objects.
        if (pending) return;
        if (fence) nextDestroyFence(device, fence, nullptr);
        if (pool) nextDestroyCommandPool(device, pool, nullptr);
        if (dst) nextDestroyBuffer(device, dst, nullptr);
        if (mem) nextFreeMemory(device, mem, nullptr);
    }

#define CHECK(fn, ...) do { VkResult r = next##fn(__VA_ARGS__); \
    if (r != VK_SUCCESS) return fail("vk" #fn, r); } while (false)

    bool copy(VkQueue queue, const Swap& swap, const VkPresentInfoKHR& present,
              VkPresentInfoKHR& forward, std::vector<unsigned char>& bytes) {
        const auto [w, h] = swap.extent;
        const bool bgra = swap.format == VK_FORMAT_B8G8R8A8_UNORM || swap.format == VK_FORMAT_B8G8R8A8_SRGB;
        if (!bgra && swap.format != VK_FORMAT_R8G8B8A8_UNORM && swap.format != VK_FORMAT_R8G8B8A8_SRGB)
            return fail("expected R8G8B8A8 or B8G8R8A8 swapchain");
        if (!swap.readable || !w || !h || w > 4096 || h > 4096)
            return fail("expected transferable single-layer image up to 4096x4096");
        std::array<VkImage, 32> images{};
        uint32_t count = images.size();
        CHECK(GetSwapchainImagesKHR, device, present.pSwapchains[0], &count, images.data());
        if (*present.pImageIndices >= count) return fail("invalid swapchain index");
        const VkImage image = images[*present.pImageIndices];
        std::array<VkPipelineStageFlags, 32> waits;
        if (present.waitSemaphoreCount > waits.size()) return fail("too many wait semaphores");
        waits.fill(VK_PIPELINE_STAGE_ALL_COMMANDS_BIT);

        bytes.resize(size_t(w) * h * 4);
        VkBufferCreateInfo b{};
        b.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO;
        b.size = bytes.size();
        b.usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        CHECK(CreateBuffer, device, &b, nullptr, &dst);
        VkMemoryRequirements req;
        nextGetBufferMemoryRequirements(device, dst, &req);
        constexpr auto flags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
        uint32_t i = 0;
        while (i < properties.memoryTypeCount && (!(req.memoryTypeBits & (1u << i)) ||
               (properties.memoryTypes[i].propertyFlags & flags) != flags)) ++i;
        if (i == properties.memoryTypeCount) return fail("no coherent staging memory");
        const VkMemoryAllocateInfo allocation{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, nullptr, req.size, i};
        CHECK(AllocateMemory, device, &allocation, nullptr, &mem);
        CHECK(BindBufferMemory, device, dst, mem, 0);

        const VkCommandPoolCreateInfo pi{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, nullptr,
                                         VK_COMMAND_POOL_CREATE_TRANSIENT_BIT, family};
        CHECK(CreateCommandPool, device, &pi, nullptr, &pool);
        const VkCommandBufferAllocateInfo ai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, nullptr,
                                              pool, VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1};
        VkCommandBuffer cmd;
        CHECK(AllocateCommandBuffers, device, &ai, &cmd);
        if (initDispatch(device, cmd) != VK_SUCCESS) return fail("cannot initialize command dispatch");
        const VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, nullptr,
                                              VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT, nullptr};
        CHECK(BeginCommandBuffer, cmd, &begin);
        VkImageMemoryBarrier transition{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, nullptr,
            VK_ACCESS_MEMORY_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT,
            VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
            VK_QUEUE_FAMILY_IGNORED, VK_QUEUE_FAMILY_IGNORED, image, {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
        nextCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                               0, 0, nullptr, 0, nullptr, 1, &transition);
        const VkBufferImageCopy region{0, 0, 0, {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, {}, {w, h, 1}};
        nextCmdCopyImageToBuffer(cmd, image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, dst, 1, &region);
        std::swap(transition.oldLayout, transition.newLayout);
        transition.srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
        transition.dstAccessMask = 0;
        const VkMemoryBarrier host{VK_STRUCTURE_TYPE_MEMORY_BARRIER, nullptr,
                                   VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_HOST_READ_BIT};
        nextCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT,
                               VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,
                               0, 1, &host, 0, nullptr, 1, &transition);
        CHECK(EndCommandBuffer, cmd);
        const VkFenceCreateInfo fi{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO, nullptr, 0};
        CHECK(CreateFence, device, &fi, nullptr, &fence);

        // The copy consumes the application's binary wait semaphores once.
        // Present only after the fence, with the original image layout restored.
        const VkSubmitInfo si{VK_STRUCTURE_TYPE_SUBMIT_INFO, nullptr, present.waitSemaphoreCount,
                              present.pWaitSemaphores, waits.data(), 1, &cmd, 0, nullptr};
        CHECK(QueueSubmit, queue, 1, &si, fence);
        pending = true;
        forward.waitSemaphoreCount = 0;
        forward.pWaitSemaphores = nullptr;
        CHECK(WaitForFences, device, 1, &fence, VK_TRUE, 30000000000ULL);
        pending = false;
        void* data = nullptr;
        CHECK(MapMemory, device, mem, 0, bytes.size(), 0, &data);
        std::memcpy(bytes.data(), data, bytes.size());
        nextUnmapMemory(device, mem);
        if (bgra)
            for (size_t p = 0; p < bytes.size(); p += 4) std::swap(bytes[p], bytes[p + 2]);
        return true;
    }
#undef CHECK
};

VkResult QueuePresentKHR(VkQueue queue, const VkPresentInfoKHR* info) {
    static const unsigned requested = requestedFrames();
    static const bool lastOnly = [] {
        const char* mode = std::getenv("MTK_RGBA_LAST_ONLY");
        return mode && !std::strcmp(mode, "1");
    }();
    std::unique_lock sequence(presentation);
    if (stopped || !requested) {
        sequence.unlock();
        return nextQueuePresentKHR(queue, info);
    }
    ++presents;
    if (lastOnly && presents < requested) {
        // Pass the application's wait semaphores through to the real present.
        const auto result = nextQueuePresentKHR(queue, info);
        if (result != VK_SUCCESS && result != VK_SUBOPTIMAL_KHR) stopCapture(false);
        return result;
    }
    const char* path = std::getenv("MTK_RGBA");
    Swap swap{};
    if (info->swapchainCount == 1) {
        std::lock_guard lock(state);
        auto it = swaps.find(*info->pSwapchains);
        if (it != swaps.end()) swap = it->second;
    }
    if (!path || !*path || !supported || !swap.readable) {
        stopCapture(false);
        fail("need MTK_RGBA, one queue family and one readable swapchain");
        return nextQueuePresentKHR(queue, info);
    }
    std::vector<unsigned char> bytes;
    VkPresentInfoKHR forward = *info;
    Readback work;
    const bool captured = work.copy(queue, swap, *info, forward, bytes);
    if (work.pending) {
        stopCapture(false);
        return VK_ERROR_DEVICE_LOST;
    }
#ifdef MTK_CPP_REPEAT
    if (heldSwap && (heldSwap != *info->pSwapchains || heldIndex != *info->pImageIndices ||
                     presentationQueue || !captured)) {
        stopCapture(false);
        return VK_ERROR_INITIALIZATION_FAILED;
    }
    const auto result = heldSwap ? VK_SUCCESS : nextQueuePresentKHR(queue, &forward);
    if (heldSwap) {
        presentationQueue = queue;
        if (info->pResults) info->pResults[0] = result;
    }
#else
    const auto result = nextQueuePresentKHR(queue, &forward);
#endif
    if (captured && (result == VK_SUCCESS || result == VK_SUBOPTIMAL_KHR)) {
        if (const char* shape = std::getenv("MTK_RGBA_EXTENT")) {
            if (!output) {
                firstExtent = swap.extent;
                FILE* fp = std::fopen(shape, "wx");
                if (!fp) {
                    fail("cannot create extent file");
                    stopCapture(false);
                    return result;
                }
                std::fprintf(fp, "%u %u\n", firstExtent.width, firstExtent.height);
                std::fclose(fp);
            } else if (firstExtent.width != swap.extent.width || firstExtent.height != swap.extent.height) {
                fail("inconsistent swapchain dimensions");
                stopCapture(false);
                return result;
            }
        }
        if (!output) {
            outputPath = path;
            output = std::fopen(path, "wbx");
        }
        if (!output) {
            fail("cannot create new MTK_RGBA file");
            stopCapture(false);
        } else if (std::fwrite(bytes.data(), 1, bytes.size(), output) != bytes.size()) {
            stopCapture(false);
        } else if (presents == requested) stopCapture(true);
    } else stopCapture(false);
    return result;
}

PFN_vkVoidFunction intercept(const char* name, PFN_vkVoidFunction next) {
    if (!next) return nullptr;
#define MATCH(fn) if (!std::strcmp(name, "vk" #fn)) return PFN_vkVoidFunction(fn);
    HOOKS(MATCH)
#undef MATCH
    return next;
}

PFN_vkVoidFunction deviceProc(VkDevice d, const char* name) {
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return PFN_vkVoidFunction(deviceProc);
    return d && getDevice ? intercept(name, getDevice(d, name)) : nullptr;
}

PFN_vkVoidFunction instanceProc(VkInstance i, const char* name) {
    if (!std::strcmp(name, "vkGetInstanceProcAddr")) return PFN_vkVoidFunction(instanceProc);
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return PFN_vkVoidFunction(deviceProc);
    if (!std::strcmp(name, "vkCreateInstance")) return PFN_vkVoidFunction(createInstance);
    // PVRCarbon looks up the downstream device constructor before passing
    // an instance handle. Forward the saved instance when we create it.
    if (!std::strcmp(name, "vkCreateDevice")) return PFN_vkVoidFunction(createDevice);
    if (!i) return nullptr;
    if (!std::strcmp(name, "vkDestroyInstance")) return PFN_vkVoidFunction(destroyInstance);
    return intercept(name, getInstance(i, name));
}

PFN_vkVoidFunction physicalProc(VkInstance i, const char* name) {
    return getPhysical ? getPhysical(i, name) : nullptr;
}
} // namespace

extern "C" VKAPI_ATTR VkResult VKAPI_CALL
vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface* info) {
    if (!info || info->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    info->loaderLayerInterfaceVersion = 2;
    info->pfnGetInstanceProcAddr = instanceProc;
    info->pfnGetDeviceProcAddr = deviceProc;
    info->pfnGetPhysicalDeviceProcAddr = physicalProc;
    return VK_SUCCESS;
}
