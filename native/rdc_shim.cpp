// Present one original RGBA8 or BGRA8 color attachment during RenderDoc replay.
// The Python caller signals just the final GetTextureData via MTK_RDC_GET.
// Keep the registries distinct when both shared libraries are loaded. GCC can
// otherwise unify function-local static objects across Vulkan layers.
#define full_layer rdc_dispatch
#include "full_layer.hpp"
#undef full_layer

namespace {
VkInstance instance;
VkDevice device;
VkSwapchainKHR swap;
VkSurfaceKHR surface;
VkCommandBuffer pending;
uint32_t imageIndex;
std::mutex mutex;
struct Image {
    VkFormat format;
    VkExtent3D extent;
    VkSampleCountFlagBits samples;
};
std::unordered_map<VkImage, Image> images;
void require(bool ok, const char *message) {
    if (!ok) {
        std::fprintf(stderr, "MTK RDC: %s\n", message);
        // This layer is loaded only in the private RenderDoc replay subprocess.
        std::_Exit(1);
    }
}
#define TRY(call) require((call) == VK_SUCCESS, #call)
template <class T, class H> T next(H handle, const char *name) {
    T fp = rdc_dispatch::resolve<T>(name, handle);
    require(fp != nullptr, name);
    return fp;
}
#define FUNC(fn) next<PFN_##fn>(device, #fn)
#define INST(fn) next<PFN_##fn>(instance, #fn)
VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *a,
                        VkInstance *out) {
    require(!instance, "multiple instances");
    auto modified = *info;
    std::vector<const char *> extensions;
    bool headless = false;
    for (uint32_t n = 0; n < info->enabledExtensionCount; n++) {
        auto ext = info->ppEnabledExtensionNames[n];
        extensions.push_back(ext);
        headless |= !std::strcmp(ext, VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME);
    }
    if (!headless)
        extensions.push_back(VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME);
    modified.enabledExtensionCount = extensions.size();
    modified.ppEnabledExtensionNames = extensions.data();
    auto r = rdc_dispatch::createInstance(&modified, a, out);
    if (r == VK_SUCCESS)
        instance = *out;
    return r;
}
VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                      const VkAllocationCallbacks *a, VkDevice *out) {
    require(!device, "multiple devices");
    auto r = rdc_dispatch::createDevice(gpu, info, a, out);
    if (r == VK_SUCCESS)
        device = *out;
    return r;
}
void destroyDevice(VkDevice d, const VkAllocationCallbacks *a) {
    require(d == device, "unexpected device");
    require(!pending, "copy not submitted");
    if (swap) {
        FUNC(vkDestroySwapchainKHR)(device, swap, nullptr);
        INST(vkDestroySurfaceKHR)(instance, surface, nullptr);
    }
    auto fn = FUNC(vkDestroyDevice);
    rdc_dispatch::destroyDevice(d);
    fn(d, a);
    device = nullptr;
}
void destroyInstance(VkInstance i, const VkAllocationCallbacks *a) {
    auto fn = INST(vkDestroyInstance);
    rdc_dispatch::destroyInstance(i);
    fn(i, a);
    instance = nullptr;
}
VkResult createImage(VkDevice d, const VkImageCreateInfo *info, const VkAllocationCallbacks *a,
                     VkImage *out) {
    auto r = FUNC(vkCreateImage)(d, info, a, out);
    if (r == VK_SUCCESS) {
        std::lock_guard<std::mutex> lock(mutex);
        images[*out] = {info->format, info->extent, info->samples};
    }
    return r;
}
void copy(VkCommandBuffer cmd, VkImage src, VkImageLayout layout, VkBuffer buffer, uint32_t count,
          const VkBufferImageCopy *region) {
    FUNC(vkCmdCopyImageToBuffer)(cmd, src, layout, buffer, count, region);
    // The marker scopes this copy to GetTextureData of the final present.
    // Other copies, such as prior texture uploads, must never trigger output.
    if (!std::getenv("MTK_RDC_GET"))
        return;
    std::lock_guard<std::mutex> lock(mutex);
    require(!swap && count == 1 && images.count(src), "expected one final read");
    const auto &image = images.at(src);
    const auto &extent = image.extent;
    VkFormat fmt = image.format;
    require(fmt == VK_FORMAT_B8G8R8A8_UNORM || fmt == VK_FORMAT_B8G8R8A8_SRGB ||
                fmt == VK_FORMAT_R8G8B8A8_UNORM || fmt == VK_FORMAT_R8G8B8A8_SRGB,
            "expected 8-bit color");
    require(layout == VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL &&
                region->imageSubresource.aspectMask == VK_IMAGE_ASPECT_COLOR_BIT &&
                region->imageSubresource.layerCount == 1 && !region->imageSubresource.baseArrayLayer &&
                !region->imageSubresource.mipLevel && !region->imageOffset.x && !region->imageOffset.y &&
                !region->imageOffset.z && extent.depth == 1 && image.samples == VK_SAMPLE_COUNT_1_BIT &&
                extent.width == region->imageExtent.width &&
                extent.height == region->imageExtent.height && extent.depth == region->imageExtent.depth,
            "expected a full 2D render target");
    // Acquire a separate presentable image on the same device. A signaled
    // fence guarantees ownership before this command buffer is submitted.
    VkHeadlessSurfaceCreateInfoEXT head{};
    head.sType = VK_STRUCTURE_TYPE_HEADLESS_SURFACE_CREATE_INFO_EXT;
    TRY(INST(vkCreateHeadlessSurfaceEXT)(instance, &head, nullptr, &surface));
    VkSwapchainCreateInfoKHR info{};
    info.sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR;
    info.surface = surface;
    info.minImageCount = 5;
    info.imageFormat = fmt;
    info.imageColorSpace = VK_COLOR_SPACE_SRGB_NONLINEAR_KHR;
    info.imageExtent = {extent.width, extent.height};
    info.imageArrayLayers = 1;
    info.imageUsage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
                      VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT;
    info.preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
    info.compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR;
    info.presentMode = VK_PRESENT_MODE_FIFO_KHR;
    info.clipped = VK_TRUE;
    TRY(FUNC(vkCreateSwapchainKHR)(device, &info, nullptr, &swap));
    uint32_t n = 0;
    TRY(FUNC(vkGetSwapchainImagesKHR)(device, swap, &n, nullptr));
    std::vector<VkImage> targets(n);
    TRY(FUNC(vkGetSwapchainImagesKHR)(device, swap, &n, targets.data()));
    VkFenceCreateInfo fi{};
    fi.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO;
    VkFence fence;
    TRY(FUNC(vkCreateFence)(device, &fi, nullptr, &fence));
    TRY(FUNC(vkAcquireNextImageKHR)(device, swap, UINT64_MAX, nullptr, fence, &imageIndex));
    TRY(FUNC(vkWaitForFences)(device, 1, &fence, VK_TRUE, UINT64_MAX));
    FUNC(vkDestroyFence)(device, fence, nullptr);
    VkImage dst = targets.at(imageIndex);
    // RenderDoc has already transitioned the source for its own transfer.
    // Leave the original image, its layout and all readback bytes untouched.
    VkImageMemoryBarrier b{};
    b.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
    b.newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
    b.dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    b.srcQueueFamilyIndex = b.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    b.image = dst;
    b.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
    FUNC(vkCmdPipelineBarrier)
    (cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, nullptr, 0, nullptr,
     1, &b);
    VkImageCopy transfer{};
    transfer.srcSubresource = transfer.dstSubresource = region->imageSubresource;
    transfer.extent = extent;
    FUNC(vkCmdCopyImage)(cmd, src, layout, dst, b.newLayout, 1, &transfer);
    b.oldLayout = b.newLayout;
    b.newLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
    b.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    b.dstAccessMask = 0;
    FUNC(vkCmdPipelineBarrier)
    (cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0, nullptr, 0,
     nullptr, 1, &b);
    pending = cmd;
    std::fprintf(stderr, "MTK RDC: copied %ux%u, format %u\n", extent.width, extent.height, fmt);
}
VkResult submit(VkQueue q, uint32_t count, const VkSubmitInfo *submits, VkFence fence) {
    auto result = FUNC(vkQueueSubmit)(q, count, submits, fence);
    // Present only after the specific command buffer has run. RenderDoc 1.24
    // submits the transfer on the graphics queue, using vkQueueSubmit.
    if (result != VK_SUCCESS || !std::getenv("MTK_RDC_GET"))
        return result;
    std::lock_guard<std::mutex> lock(mutex);
    for (uint32_t i = 0; i < count; i++)
        for (uint32_t j = 0; j < submits[i].commandBufferCount; j++) {
            if (!pending || submits[i].pCommandBuffers[j] != pending)
                continue;
            TRY(FUNC(vkQueueWaitIdle)(q));
            VkPresentInfoKHR info{};
            info.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR;
            info.swapchainCount = 1;
            info.pSwapchains = &swap;
            info.pImageIndices = &imageIndex;
            TRY(FUNC(vkQueuePresentKHR)(q, &info));
            TRY(FUNC(vkQueueWaitIdle)(q));
            pending = nullptr;
            std::fprintf(stderr, "MTK RDC: presented live image\n");
        }
    return result;
}
} // namespace
static const char *const *full_device_commands() {
    static const char *names[] = {"vkCreateImage",          "vkQueueSubmit",
                                  "vkCmdCopyImageToBuffer", "vkCreateSwapchainKHR",
                                  "vkDestroySwapchainKHR",  "vkCreateFence",
                                  "vkAcquireNextImageKHR",  "vkWaitForFences",
                                  "vkDestroyFence",         "vkCmdPipelineBarrier",
                                  "vkCmdCopyImage",         "vkQueueWaitIdle",
                                  "vkQueuePresentKHR",      nullptr};
    return names;
}
static const char *const *full_instance_commands() {
    static const char *names[] = {"vkCreateHeadlessSurfaceEXT", "vkDestroySurfaceKHR", nullptr};
    return names;
}
static PFN_vkVoidFunction generated(const char *name) {
#define HOOK(fn, impl)                                                                                  \
    if (!std::strcmp(#fn, name))                                                                        \
    return reinterpret_cast<PFN_vkVoidFunction>(static_cast<PFN_##fn>(impl))
    HOOK(vkCreateInstance, createInstance);
    HOOK(vkDestroyInstance, destroyInstance);
    HOOK(vkCreateDevice, createDevice);
    HOOK(vkDestroyDevice, destroyDevice);
    HOOK(vkCreateImage, createImage);
    HOOK(vkCmdCopyImageToBuffer, copy);
    HOOK(vkQueueSubmit, submit);
    return nullptr;
}
