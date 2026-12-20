#if 0
# Build with "bash tests/trim_scene.cpp /tmp/scene". Requires Vulkan headers,
# libvulkan, glslangValidator and a C++17 compiler. Keep shader source inline
# so the fixture needs no binary assets or current working directory at runtime.
set -eu
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
cat > "$d/shape.vert" <<'VERT'
#version 450
// Four disjoint 40-pixel columns. Each draw emits two triangles making a kite.
layout(push_constant) uniform State { vec4 rect; vec4 tint; } pc;
layout(location = 0) out vec4 color;
const vec2 xy[6] = vec2[6](vec2(-1, 0), vec2(0, -1), vec2(1, 0),
                            vec2(-1, 0), vec2(1, 0), vec2(0, 1));
void main() {
    vec2 pos = pc.rect.xy + xy[gl_VertexIndex] * pc.rect.zw;
    gl_Position = vec4(pos / vec2(80, 45) - 1, 0, 1);
    color = pc.tint;
}
VERT
cat > "$d/shape.frag" <<'FRAG'
#version 450
layout(location = 0) in vec4 color;
layout(location = 0) out vec4 target;
void main() { target = color; }
FRAG
for stage in vert frag; do
    glslangValidator -V "$d/shape.$stage" --vn "$stage" -o "$d/$stage.h"
done
"${CXX:-c++}" -std=c++17 -Wall -Wextra -Werror -Wno-missing-field-initializers \
    -I"$d" "$0" -lvulkan -o "${1:-scene}"
exit 0
#endif

// Six standalone presents. The optional inclusive draw range applies to every
// frame. The reference comes directly from omitting calls in the application.
#include <vulkan/vulkan.h>
#include <cstdio>
#include <cstdlib>
#include "vert.h"
#include "frag.h"

#define CHECK(call) do { VkResult code = (call); if (code != VK_SUCCESS) { \
    std::fprintf(stderr, "%s failed (%d)\n", #call, code); return 1; } } while (0)

static int indexOf(const char* arg) {
    return arg[0] >= '0' && arg[0] <= '3' && !arg[1] ? arg[0] - '0' : -1;
}

int main(int argc, char** argv) {
    const int first = argc == 3 ? indexOf(argv[1]) : 0;
    const int last = argc == 3 ? indexOf(argv[2]) : 3;
    if ((argc != 1 && argc != 3) || first < 0 || last < first) {
        std::fprintf(stderr, "usage: %s [FIRST_DRAW LAST_DRAW] (inclusive, 0..3)\n", argv[0]);
        return 2;
    }
    constexpr uint32_t count = 5;
    constexpr VkExtent2D size{160, 90};
    constexpr VkFormat format = VK_FORMAT_B8G8R8A8_UNORM;
    VkApplicationInfo info{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    info.pApplicationName = "Kites";
    info.apiVersion = VK_API_VERSION_1_1;
    const char* extensions[] = {VK_KHR_SURFACE_EXTENSION_NAME, VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME};
    VkInstanceCreateInfo ic{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ic.pApplicationInfo = &info;
    ic.enabledExtensionCount = 2;
    ic.ppEnabledExtensionNames = extensions;
    VkInstance instance;
    CHECK(vkCreateInstance(&ic, nullptr, &instance));
    // The fixture targets one Mesa lavapipe physical device, queue family 0.
    uint32_t n = 1;
    VkPhysicalDevice gpu;
    CHECK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    if (!n) return 1;
    const float priority = 1.f;
    VkDeviceQueueCreateInfo qc{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    qc.queueCount = 1;
    qc.pQueuePriorities = &priority;
    const char* ext = VK_KHR_SWAPCHAIN_EXTENSION_NAME;
    VkDeviceCreateInfo dc{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dc.queueCreateInfoCount = 1;
    dc.pQueueCreateInfos = &qc;
    dc.enabledExtensionCount = 1;
    dc.ppEnabledExtensionNames = &ext;
    VkDevice dev;
    CHECK(vkCreateDevice(gpu, &dc, nullptr, &dev));
    VkQueue queue;
    vkGetDeviceQueue(dev, 0, 0, &queue);
    auto headless = reinterpret_cast<PFN_vkCreateHeadlessSurfaceEXT>(
        vkGetInstanceProcAddr(instance, "vkCreateHeadlessSurfaceEXT"));
    if (!headless) return 1;
    VkHeadlessSurfaceCreateInfoEXT hc{VK_STRUCTURE_TYPE_HEADLESS_SURFACE_CREATE_INFO_EXT};
    VkSurfaceKHR surface;
    CHECK(headless(instance, &hc, nullptr, &surface));

    VkSwapchainCreateInfoKHR sc{VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR};
    sc.surface = surface;
    sc.minImageCount = count;
    sc.imageFormat = format;
    sc.imageColorSpace = VK_COLOR_SPACE_SRGB_NONLINEAR_KHR;
    sc.imageExtent = size;
    sc.imageArrayLayers = 1;
    sc.imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
    sc.compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR;
    sc.preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
    sc.presentMode = VK_PRESENT_MODE_FIFO_KHR;
    sc.clipped = VK_TRUE;
    VkSwapchainKHR swap;
    CHECK(vkCreateSwapchainKHR(dev, &sc, nullptr, &swap));
    VkImage images[count];
    n = count;
    CHECK(vkGetSwapchainImagesKHR(dev, swap, &n, images));
    if (n != count) return 1;
    VkAttachmentDescription attachment{};
    attachment.format = format;
    attachment.samples = VK_SAMPLE_COUNT_1_BIT;
    attachment.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR;
    attachment.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
    attachment.stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE;
    attachment.stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE;
    attachment.finalLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
    VkAttachmentReference ref{0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
    VkSubpassDescription sub{};
    sub.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
    sub.colorAttachmentCount = 1;
    sub.pColorAttachments = &ref;
    VkRenderPassCreateInfo rc{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
    rc.attachmentCount = 1;
    rc.pAttachments = &attachment;
    rc.subpassCount = 1;
    rc.pSubpasses = &sub;
    VkRenderPass pass;
    CHECK(vkCreateRenderPass(dev, &rc, nullptr, &pass));
    VkImageView view[count];
    VkFramebuffer frame[count];
    for (uint32_t i = 0; i < count; ++i) {
        VkImageViewCreateInfo vc{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vc.image = images[i];
        vc.viewType = VK_IMAGE_VIEW_TYPE_2D;
        vc.format = format;
        vc.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        CHECK(vkCreateImageView(dev, &vc, nullptr, &view[i]));
        VkFramebufferCreateInfo fc{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
        fc.renderPass = pass;
        fc.attachmentCount = 1;
        fc.pAttachments = &view[i];
        fc.width = size.width;
        fc.height = size.height;
        fc.layers = 1;
        CHECK(vkCreateFramebuffer(dev, &fc, nullptr, &frame[i]));
    }

    VkShaderModuleCreateInfo module{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    module.pCode = vert;
    module.codeSize = sizeof(vert);
    VkShaderModule vs, fs;
    CHECK(vkCreateShaderModule(dev, &module, nullptr, &vs));
    module.pCode = frag;
    module.codeSize = sizeof(frag);
    CHECK(vkCreateShaderModule(dev, &module, nullptr, &fs));
    VkPipelineShaderStageCreateInfo stages[2] = {
        {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
         VK_SHADER_STAGE_VERTEX_BIT, vs, "main"},
        {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
         VK_SHADER_STAGE_FRAGMENT_BIT, fs, "main"}
    };
    VkPushConstantRange range{VK_SHADER_STAGE_VERTEX_BIT, 0, 8 * sizeof(float)};
    VkPipelineLayoutCreateInfo lc{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    lc.pushConstantRangeCount = 1;
    lc.pPushConstantRanges = &range;
    VkPipelineLayout layout;
    CHECK(vkCreatePipelineLayout(dev, &lc, nullptr, &layout));
    VkPipelineVertexInputStateCreateInfo vi{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    VkPipelineInputAssemblyStateCreateInfo ia{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
    ia.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    VkViewport viewport{0.f, 0.f, 160.f, 90.f, 0.f, 1.f};
    VkRect2D rect{{0, 0}, size};
    VkPipelineViewportStateCreateInfo vp{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    vp.viewportCount = vp.scissorCount = 1;
    vp.pViewports = &viewport;
    vp.pScissors = &rect;
    VkPipelineRasterizationStateCreateInfo rs{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    rs.lineWidth = 1.f;
    VkPipelineMultisampleStateCreateInfo ms{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
    ms.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
    VkPipelineColorBlendAttachmentState ca{};
    ca.colorWriteMask = 15;
    VkPipelineColorBlendStateCreateInfo cb{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
    cb.attachmentCount = 1;
    cb.pAttachments = &ca;
    VkGraphicsPipelineCreateInfo pc{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
    pc.stageCount = 2;
    pc.pStages = stages;
    pc.pVertexInputState = &vi;
    pc.pInputAssemblyState = &ia;
    pc.pViewportState = &vp;
    pc.pRasterizationState = &rs;
    pc.pMultisampleState = &ms;
    pc.pColorBlendState = &cb;
    pc.layout = layout;
    pc.renderPass = pass;
    VkPipeline pipeline;
    CHECK(vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &pc, nullptr, &pipeline));

    VkCommandPoolCreateInfo cp{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(dev, &cp, nullptr, &pool));
    VkCommandBufferAllocateInfo ba{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    ba.commandPool = pool;
    ba.commandBufferCount = 1;
    VkFenceCreateInfo fenceInfo{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    VkFence ready;
    CHECK(vkCreateFence(dev, &fenceInfo, nullptr, &ready));
    for (int t = 0; t < 6; ++t) {
        uint32_t index;
        CHECK(vkAcquireNextImageKHR(dev, swap, UINT64_MAX, VK_NULL_HANDLE, ready, &index));
        CHECK(vkWaitForFences(dev, 1, &ready, VK_TRUE, UINT64_MAX));
        CHECK(vkResetFences(dev, 1, &ready));
        VkCommandBuffer cmd;
        CHECK(vkAllocateCommandBuffers(dev, &ba, &cmd));
        VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
        CHECK(vkBeginCommandBuffer(cmd, &begin));
        VkClearValue clear{};
        clear.color = {{.028f, .05f, .095f, 1.f}};
        VkRenderPassBeginInfo draw{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
        draw.framebuffer = frame[index];
        draw.renderPass = pass;
        draw.renderArea = rect;
        draw.clearValueCount = 1;
        draw.pClearValues = &clear;
        vkCmdBeginRenderPass(cmd, &draw, VK_SUBPASS_CONTENTS_INLINE);
        vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
        for (int i = first; i <= last; ++i) {
            constexpr float tint[4][3] = {{.99f,.32f,.24f}, {1.f,.74f,.14f},
                                           {.14f,.88f,.68f}, {.33f,.62f,1.f}};
            const float state[] = {20.f + 40.f * i, 30.f + 6.f * ((t + 2 * i) % 6),
                                   16.f, 22.f, tint[i][0], tint[i][1], tint[i][2], 1.f};
            vkCmdPushConstants(cmd, layout, range.stageFlags, 0, sizeof(state), state);
            vkCmdDraw(cmd, 6, 1, 0, 0);
        }
        vkCmdEndRenderPass(cmd);
        CHECK(vkEndCommandBuffer(cmd));
        VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        submit.commandBufferCount = 1;
        submit.pCommandBuffers = &cmd;
        CHECK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
        CHECK(vkQueueWaitIdle(queue));
        VkPresentInfoKHR present{VK_STRUCTURE_TYPE_PRESENT_INFO_KHR};
        present.swapchainCount = 1;
        present.pSwapchains = &swap;
        present.pImageIndices = &index;
        CHECK(vkQueuePresentKHR(queue, &present));
    }
    CHECK(vkDeviceWaitIdle(dev));
    vkDestroyFence(dev, ready, nullptr);
    vkDestroyCommandPool(dev, pool, nullptr);
    vkDestroyPipeline(dev, pipeline, nullptr);
    vkDestroyPipelineLayout(dev, layout, nullptr);
    vkDestroyShaderModule(dev, fs, nullptr);
    vkDestroyShaderModule(dev, vs, nullptr);
    for (uint32_t i = 0; i < count; ++i) {
        vkDestroyFramebuffer(dev, frame[i], nullptr);
        vkDestroyImageView(dev, view[i], nullptr);
    }
    vkDestroyRenderPass(dev, pass, nullptr);
    vkDestroySwapchainKHR(dev, swap, nullptr);
    vkDestroyDevice(dev, nullptr);
    vkDestroySurfaceKHR(instance, surface, nullptr);
    vkDestroyInstance(instance, nullptr);
}
