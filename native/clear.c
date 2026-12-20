/* Replay a single full-image clear on an offscreen Vulkan image. The decoder
 * sends width, height (uint32) and four float32 channels in little-endian
 * order. The output is tightly packed RGBA8, with no row pitch or header. */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <vulkan/vulkan.h>

static VkInstance instance;
static VkDevice device;
static VkImage image;
static VkBuffer staging;
static VkDeviceMemory image_mem, staging_mem;
static VkCommandPool pool;
static VkPhysicalDeviceMemoryProperties memory;

static void cleanup(void) {
    if (device) {
        vkDeviceWaitIdle(device);
        vkDestroyCommandPool(device, pool, NULL);
        vkDestroyBuffer(device, staging, NULL);
        vkDestroyImage(device, image, NULL);
        vkFreeMemory(device, staging_mem, NULL);
        vkFreeMemory(device, image_mem, NULL);
        vkDestroyDevice(device, NULL);
    }
    if (instance) vkDestroyInstance(instance, NULL);
}

static void fail(const char *message) {
    fprintf(stderr, "mtk-clear: %s\n", message);
    exit(EXIT_FAILURE);
}

#define CHECK(call) do { VkResult status = (call); if (status != VK_SUCCESS) { \
    fprintf(stderr, "%s returned %d\n", #call, status); \
    fail("Vulkan operation failed"); \
} } while (0)

static void allocate(VkMemoryRequirements req, VkMemoryPropertyFlags flags,
                     VkDeviceMemory *result) {
    uint32_t t;
    for (t = 0; t < memory.memoryTypeCount; ++t)
        if ((req.memoryTypeBits & (1u << t)) &&
            (memory.memoryTypes[t].propertyFlags & flags) == flags) break;
    if (t == memory.memoryTypeCount) fail("no suitable memory type");
    VkMemoryAllocateInfo info = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = req.size, .memoryTypeIndex = t
    };
    CHECK(vkAllocateMemory(device, &info, NULL, result));
}

static VkQueue initialize(void) {
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    CHECK(vkCreateInstance(&ici, NULL, &instance));
    VkPhysicalDevice physical;
    uint32_t count = 1;
    VkResult result = vkEnumeratePhysicalDevices(instance, &count, &physical);
    if ((result != VK_SUCCESS && result != VK_INCOMPLETE) || !count)
        fail("no Vulkan physical device");
    vkGetPhysicalDeviceMemoryProperties(physical, &memory);
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &count, NULL);
    VkQueueFamilyProperties *families = calloc(count, sizeof(*families));
    if (!families) fail("cannot allocate queue list");
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &count, families);
    uint32_t family = 0;
    while (family < count && !(families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT))
        ++family;
    free(families);
    if (family == count) fail("no graphics queue");

    float priority = 1.f;
    VkDeviceQueueCreateInfo qi = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = family,
        .queueCount = 1, .pQueuePriorities = &priority
    };
    VkDeviceCreateInfo di = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi
    };
    CHECK(vkCreateDevice(physical, &di, NULL, &device));
    VkQueue queue;
    vkGetDeviceQueue(device, family, 0, &queue);
    VkCommandPoolCreateInfo pi = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = family
    };
    CHECK(vkCreateCommandPool(device, &pi, NULL, &pool));
    return queue;
}

static void create_resources(VkExtent3D extent, size_t size) {
    VkImageCreateInfo ii = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_R8G8B8A8_UNORM,
        .extent = extent, .mipLevels = 1, .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT
    };
    CHECK(vkCreateImage(device, &ii, NULL, &image));
    VkMemoryRequirements req;
    vkGetImageMemoryRequirements(device, image, &req);
    allocate(req, 0, &image_mem);
    CHECK(vkBindImageMemory(device, image, image_mem, 0));
    VkBufferCreateInfo bi = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = size, .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT
    };
    CHECK(vkCreateBuffer(device, &bi, NULL, &staging));
    vkGetBufferMemoryRequirements(device, staging, &req);
    allocate(req, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
             &staging_mem);
    CHECK(vkBindBufferMemory(device, staging, staging_mem, 0));
}

static void clear(VkQueue queue, VkExtent3D extent, const VkClearColorValue *color) {
    VkCommandBufferAllocateInfo ai = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = pool, .commandBufferCount = 1
    };
    VkCommandBuffer cmd;
    CHECK(vkAllocateCommandBuffers(device, &ai, &cmd));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CHECK(vkBeginCommandBuffer(cmd, &begin));
    VkImageMemoryBarrier barrier = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = image, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 }
    };
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 0, NULL, 0, NULL, 1, &barrier);
    vkCmdClearColorImage(cmd, image, barrier.newLayout, color, 1, &barrier.subresourceRange);

    /* Read back in place of the original presentation. */
    barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    barrier.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    barrier.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
    barrier.newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 0, NULL, 0, NULL, 1, &barrier);
    VkBufferImageCopy region = {
        .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = extent
    };
    vkCmdCopyImageToBuffer(cmd, image, barrier.newLayout, staging, 1, &region);
    VkMemoryBarrier host = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT
    };
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                         0, 1, &host, 0, NULL, 0, NULL);
    CHECK(vkEndCommandBuffer(cmd));
    VkSubmitInfo si = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cmd
    };
    CHECK(vkQueueSubmit(queue, 1, &si, VK_NULL_HANDLE));
    CHECK(vkQueueWaitIdle(queue));
}

int main(void) {
    VkExtent3D extent = {.depth = 1};
    VkClearColorValue color;
    if (fread(&extent.width, 4, 1, stdin) != 1 || fread(&extent.height, 4, 1, stdin) != 1 ||
        fread(color.float32, 4, 4, stdin) != 4 || getchar() != EOF || ferror(stdin))
        fail("invalid clear parameters");
    if (!extent.width || !extent.height || extent.width > 4096 || extent.height > 4096)
        fail("invalid dimensions");
    for (unsigned i = 0; i < 4; ++i)
        if (!isfinite(color.float32[i])) fail("non-finite color");
    if (atexit(cleanup)) fail("cannot register cleanup");

    size_t size = extent.width * extent.height * 4;
    VkQueue queue = initialize();
    create_resources(extent, size);
    clear(queue, extent, &color);
    void *ptr;
    CHECK(vkMapMemory(device, staging_mem, 0, size, 0, &ptr));
    size_t written = fwrite(ptr, 1, size, stdout);
    vkUnmapMemory(device, staging_mem);
    if (written != size || fflush(stdout)) fail("write failed");
    return 0;
}
