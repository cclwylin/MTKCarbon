// Offscreen frame loop for the VK-GL-CTS SimpleDraw triangle-list source.
// build.py generates SimpleDraw.inc and compiles the original VertexFetch pair.
// A queue-idle boundary follows every copy to the reusable 160x90 RGBA8 buffer.
#include <vulkan/vulkan.h>
#include <array>
#include <charconv>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>
#include "vert.inc"
#include "frag.inc"

namespace {
struct Vec4 {
    float x, y, z, w;
    Vec4(float x, float y, float z, float w) : x(x), y(y), z(z), w(w) {}
};
struct VertexElementData {
    Vec4 position, color;
    int32_t index;
    VertexElementData(Vec4 p, Vec4 c, int32_t i) : position(p), color(c), index(i) {}
};
static_assert(sizeof(VertexElementData) == 36);
#include "SimpleDraw.inc"

constexpr uint32_t width = 160, height = 90, bytes = width * height * 4;
constexpr VkFormat format = VK_FORMAT_R8G8B8A8_UNORM;

void check(VkResult result, const char* command) {
    if (result != VK_SUCCESS)
        throw std::runtime_error(std::string(command) + " failed " + std::to_string(result));
}
#define CHECK(fn, ...) check(fn(__VA_ARGS__), #fn)

struct Buffer {
    VkBuffer buffer{};
    VkDeviceMemory memory{};
};

struct Batch {
    SimpleDraw draw;
    VkInstance instance{};
    VkPhysicalDevice gpu{};
    VkPhysicalDeviceMemoryProperties memory{};
    VkDevice device{};
    VkQueue queue{};
    VkCommandPool pool{};
    VkCommandBuffer cmd{};
    VkImage image{};
    VkDeviceMemory pixels{};
    VkImageView view{};
    VkRenderPass pass{};
    VkFramebuffer framebuffer{};
    VkPipelineLayout layout{};
    VkPipeline pipeline{};
    VkShaderModule shaders[2]{};
    Buffer vertices, readback;

    void initialize() {
        VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
        app.pApplicationName = "CTS SimpleDraw batch";
        app.apiVersion = VK_API_VERSION_1_0;
        VkInstanceCreateInfo create{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
        create.pApplicationInfo = &app;
        CHECK(vkCreateInstance, &create, nullptr, &instance);
        uint32_t count = 1;
        CHECK(vkEnumeratePhysicalDevices, instance, &count, &gpu);
        if (count != 1) throw std::runtime_error("select lavapipe only");
        vkGetPhysicalDeviceMemoryProperties(gpu, &memory);
        uint32_t families = 0;
        vkGetPhysicalDeviceQueueFamilyProperties(gpu, &families, nullptr);
        std::vector<VkQueueFamilyProperties> properties(families);
        vkGetPhysicalDeviceQueueFamilyProperties(gpu, &families, properties.data());
        uint32_t family = 0;
        while (family < families && !(properties[family].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ++family;
        if (family == families) throw std::runtime_error("missing graphics queue");
        const float priority = 1;
        VkDeviceQueueCreateInfo queues{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
        queues.queueFamilyIndex = family;
        queues.queueCount = 1;
        queues.pQueuePriorities = &priority;
        VkDeviceCreateInfo dev{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
        dev.queueCreateInfoCount = 1;
        dev.pQueueCreateInfos = &queues;
        CHECK(vkCreateDevice, gpu, &dev, nullptr, &device);
        vkGetDeviceQueue(device, family, 0, &queue);
        VkCommandPoolCreateInfo cp{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
        cp.flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT;
        cp.queueFamilyIndex = family;
        CHECK(vkCreateCommandPool, device, &cp, nullptr, &pool);
        VkCommandBufferAllocateInfo cb{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
        cb.commandPool = pool;
        cb.commandBufferCount = 1;
        CHECK(vkAllocateCommandBuffers, device, &cb, &cmd);
        makeBuffer(vertices, draw.m_data.size() * sizeof(VertexElementData), VK_BUFFER_USAGE_VERTEX_BUFFER_BIT);
        makeBuffer(readback, bytes, VK_BUFFER_USAGE_TRANSFER_DST_BIT);
        target();
        graphics();
    }

    void allocate(VkDeviceMemory& out, VkMemoryRequirements req, uint32_t required) {
        for (unsigned i = 0; i < memory.memoryTypeCount; ++i) {
            if (!(req.memoryTypeBits & (1u << i)) ||
                (memory.memoryTypes[i].propertyFlags & required) != required) continue;
            VkMemoryAllocateInfo info{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
            info.memoryTypeIndex = i;
            info.allocationSize = req.size;
            CHECK(vkAllocateMemory, device, &info, nullptr, &out);
            return;
        }
        throw std::runtime_error("missing memory type");
    }

    void makeBuffer(Buffer& buf, VkDeviceSize size, VkBufferUsageFlags usage) {
        VkBufferCreateInfo info{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
        info.size = size;
        info.usage = usage;
        CHECK(vkCreateBuffer, device, &info, nullptr, &buf.buffer);
        VkMemoryRequirements req{};
        vkGetBufferMemoryRequirements(device, buf.buffer, &req);
        allocate(buf.memory, req, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        CHECK(vkBindBufferMemory, device, buf.buffer, buf.memory, 0);
    }

    void target() {
        VkImageCreateInfo color{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
        color.imageType = VK_IMAGE_TYPE_2D;
        color.format = format;
        color.extent = {width, height, 1};
        color.mipLevels = color.arrayLayers = 1;
        color.samples = VK_SAMPLE_COUNT_1_BIT;
        color.usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT;
        CHECK(vkCreateImage, device, &color, nullptr, &image);
        VkMemoryRequirements req{};
        vkGetImageMemoryRequirements(device, image, &req);
        allocate(pixels, req, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
        CHECK(vkBindImageMemory, device, image, pixels, 0);
        VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vi.image = image;
        vi.viewType = VK_IMAGE_VIEW_TYPE_2D;
        vi.format = format;
        vi.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        CHECK(vkCreateImageView, device, &vi, nullptr, &view);
        VkAttachmentDescription a{};
        a.format = format;
        a.samples = VK_SAMPLE_COUNT_1_BIT;
        a.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR;
        a.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
        a.stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE;
        a.stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE;
        a.finalLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        VkAttachmentReference ref{0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
        VkSubpassDescription sub{};
        sub.colorAttachmentCount = 1;
        sub.pColorAttachments = &ref;
        VkSubpassDependency transfer{0, VK_SUBPASS_EXTERNAL, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT,
            VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT, 0};
        VkRenderPassCreateInfo render{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
        render.attachmentCount = render.subpassCount = render.dependencyCount = 1;
        render.pAttachments = &a;
        render.pSubpasses = &sub;
        render.pDependencies = &transfer;
        CHECK(vkCreateRenderPass, device, &render, nullptr, &pass);
        VkFramebufferCreateInfo fb{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
        fb.renderPass = pass;
        fb.attachmentCount = 1;
        fb.pAttachments = &view;
        fb.width = width;
        fb.height = height;
        fb.layers = 1;
        CHECK(vkCreateFramebuffer, device, &fb, nullptr, &framebuffer);
    }

    void graphics() {
        VkPipelineShaderStageCreateInfo stages[2]{};
        for (unsigned i = 0; i < 2; ++i) {
            VkShaderModuleCreateInfo module{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
            module.codeSize = i ? sizeof(frag) : sizeof(vert);
            module.pCode = i ? frag : vert;
            CHECK(vkCreateShaderModule, device, &module, nullptr, &shaders[i]);
            stages[i].sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
            stages[i].stage = i ? VK_SHADER_STAGE_FRAGMENT_BIT : VK_SHADER_STAGE_VERTEX_BIT;
            stages[i].module = shaders[i];
            stages[i].pName = "main";
        }
        VkVertexInputBindingDescription binding{0, sizeof(VertexElementData), VK_VERTEX_INPUT_RATE_VERTEX};
        VkVertexInputAttributeDescription attributes[] = {
            {0, 0, VK_FORMAT_R32G32B32A32_SFLOAT, 0}, {1, 0, VK_FORMAT_R32G32B32A32_SFLOAT, 16},
            {2, 0, VK_FORMAT_R32_SINT, 32}};
        VkPipelineVertexInputStateCreateInfo input{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
        input.vertexBindingDescriptionCount = 1;
        input.pVertexBindingDescriptions = &binding;
        input.vertexAttributeDescriptionCount = 3;
        input.pVertexAttributeDescriptions = attributes;
        VkPipelineInputAssemblyStateCreateInfo assembly{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
        assembly.topology = draw.m_topology;
        VkViewport viewport{0, 0, width, height, 0, 1};
        VkRect2D scissor{{0, 0}, {width, height}};
        VkPipelineViewportStateCreateInfo area{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
        area.viewportCount = area.scissorCount = 1;
        area.pViewports = &viewport;
        area.pScissors = &scissor;
        VkPipelineRasterizationStateCreateInfo raster{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
        raster.lineWidth = 1;
        VkPipelineMultisampleStateCreateInfo samples{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
        samples.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
        VkPipelineColorBlendAttachmentState rgba{};
        rgba.colorWriteMask = 15;
        VkPipelineColorBlendStateCreateInfo blend{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
        blend.attachmentCount = 1;
        blend.pAttachments = &rgba;
        VkPipelineLayoutCreateInfo li{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
        CHECK(vkCreatePipelineLayout, device, &li, nullptr, &layout);
        VkGraphicsPipelineCreateInfo pi{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
        pi.stageCount = 2;
        pi.pStages = stages;
        pi.pVertexInputState = &input;
        pi.pInputAssemblyState = &assembly;
        pi.pViewportState = &area;
        pi.pRasterizationState = &raster;
        pi.pMultisampleState = &samples;
        pi.pColorBlendState = &blend;
        pi.layout = layout;
        pi.renderPass = pass;
        CHECK(vkCreateGraphicsPipelines, device, VK_NULL_HANDLE, 1, &pi, nullptr, &pipeline);
    }

    void frame(unsigned index, std::ofstream& out) {
        // Frame zero uses the original blue. The next 999 colors encode
        // distinct frame indices. The CTS shader signals a bad vertex ID in red.
        const uint8_t r = index & 255u, g = (index >> 8) * 64u;
        const auto size = draw.m_data.size() * sizeof(VertexElementData);
        for (auto& v : draw.m_data) v.color = Vec4(r / 255.f, g / 255.f, 1, 1);
        void* ptr{};
        CHECK(vkMapMemory, device, vertices.memory, 0, size, 0, &ptr);
        std::memcpy(ptr, draw.m_data.data(), size);
        vkUnmapMemory(device, vertices.memory);
        if (index) CHECK(vkResetCommandBuffer, cmd, 0);
        VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        CHECK(vkBeginCommandBuffer, cmd, &begin);
        VkClearValue black{};
        black.color.float32[3] = 1;
        VkRenderPassBeginInfo render{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
        render.renderPass = pass;
        render.framebuffer = framebuffer;
        render.renderArea.extent = {width, height};
        render.clearValueCount = 1;
        render.pClearValues = &black;
        vkCmdBeginRenderPass(cmd, &render, VK_SUBPASS_CONTENTS_INLINE);
        draw.record(cmd, pipeline, vertices.buffer);
        vkCmdEndRenderPass(cmd);
        VkBufferImageCopy copy{};
        copy.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        copy.imageExtent = {width, height, 1};
        vkCmdCopyImageToBuffer(cmd, image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, readback.buffer, 1, &copy);
        VkMemoryBarrier host{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
        host.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
        host.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0,
                             1, &host, 0, nullptr, 0, nullptr);
        CHECK(vkEndCommandBuffer, cmd);
        VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        submit.commandBufferCount = 1;
        submit.pCommandBuffers = &cmd;
        CHECK(vkQueueSubmit, queue, 1, &submit, VK_NULL_HANDLE);
        CHECK(vkQueueWaitIdle, queue);
        if (!out.is_open()) return;
        CHECK(vkMapMemory, device, readback.memory, 0, bytes, 0, &ptr);
        const char* data = static_cast<const char*>(ptr);
        const uint8_t expected[] = {r, g, 255, 255}, background[] = {0, 0, 0, 255};
        bool ok = !std::memcmp(data + 4 * ((height / 2) * width + width / 2), expected, 4) &&
                  !std::memcmp(data, background, 4);
        out.write(data, bytes);
        vkUnmapMemory(device, readback.memory);
        if (!ok || !out) throw std::runtime_error("invalid readback at frame " + std::to_string(index));
    }

    ~Batch() {
        if (device) {
            vkDeviceWaitIdle(device);
            vkDestroyCommandPool(device, pool, nullptr);
            vkDestroyPipeline(device, pipeline, nullptr);
            vkDestroyPipelineLayout(device, layout, nullptr);
            for (auto s : shaders) vkDestroyShaderModule(device, s, nullptr);
            vkDestroyFramebuffer(device, framebuffer, nullptr);
            vkDestroyRenderPass(device, pass, nullptr);
            vkDestroyImageView(device, view, nullptr);
            vkDestroyImage(device, image, nullptr);
            vkFreeMemory(device, pixels, nullptr);
            for (auto b : {vertices, readback}) {
                vkDestroyBuffer(device, b.buffer, nullptr);
                vkFreeMemory(device, b.memory, nullptr);
            }
            vkDestroyDevice(device, nullptr);
        }
        if (instance) vkDestroyInstance(instance, nullptr);
    }
};
} // namespace

int main(int argc, char** argv) {
    try {
        unsigned count = 1000;
        const char* output = nullptr;
        for (int i = 1; i < argc; ++i) {
            const std::string option = argv[i];
            if (option == "--output" && ++i < argc) output = argv[i];
            else if (option == "--frames" && ++i < argc) {
                auto end = argv[i] + std::strlen(argv[i]);
                auto r = std::from_chars(argv[i], end, count);
                if (r.ec != std::errc{} || r.ptr != end || !count || count > 1000)
                    throw std::runtime_error("frames must be 1 through 1000");
            } else throw std::runtime_error("usage: deqp1000 [--frames N] [--output PATH]");
        }
        std::ofstream out;
        if (output) {
            out.open(output, std::ios::binary);
            if (!out) throw std::runtime_error("cannot open output");
        }
        Batch app;
        app.initialize();
        for (unsigned i = 0; i < count; ++i) app.frame(i, out);
        if (output) {
            out.close();
            if (!out) throw std::runtime_error("failed writing output");
        }
        std::printf("SimpleDraw triangle list: %u frames, %ux%u RGBA8\n", count, width, height);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
}
