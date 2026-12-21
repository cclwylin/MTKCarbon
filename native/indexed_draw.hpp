#pragma once
// Common offscreen Vulkan 1.0 renderer for the two pinned GLSL profiles.
// Output is tightly packed RGBA8 in row order.
#include <vulkan/vulkan.hpp>
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <stdexcept>

namespace indexed {
using Format = vk::Format;
using Aspect = vk::ImageAspectFlagBits;
using Layout = vk::ImageLayout;
using Stage = vk::PipelineStageFlagBits;
using Access = vk::AccessFlagBits;
using Shader = vk::ShaderStageFlagBits;
using Usage = vk::BufferUsageFlagBits;
constexpr auto colorFormat = Format::eR8G8B8A8Unorm;

template<bool Headless>
struct Frame {
    uint32_t width, height;
    std::array<float, 4> clear;
    std::array<uint32_t, Headless ? 3 : 1> counts;
    uint32_t vertBytes, fragBytes;
    std::array<float, 18> vertices;
    std::array<uint32_t, 3> indices;
    std::array<float, 48> matrices;
    std::array<uint32_t, Headless ? 257 : 343> vert;
    std::array<uint32_t, 125> frag;
};

struct Allocator {
    vk::Device device;
    vk::PhysicalDeviceMemoryProperties props;

    vk::UniqueDeviceMemory allocate(vk::MemoryRequirements req, vk::MemoryPropertyFlags flags) const {
        for (uint32_t i = 0; i < props.memoryTypeCount; ++i) {
            if ((req.memoryTypeBits & (1u << i)) && (props.memoryTypes[i].propertyFlags & flags) == flags)
                return device.allocateMemoryUnique(vk::MemoryAllocateInfo(req.size, i));
        }
        throw std::runtime_error("no compatible Vulkan memory type");
    }
};

struct Buffer {
    vk::UniqueDeviceMemory memory;
    vk::UniqueBuffer buffer;

    Buffer() = default;
    Buffer(const Allocator& a, vk::DeviceSize size, vk::BufferUsageFlags usage) {
        buffer = a.device.createBufferUnique(vk::BufferCreateInfo({}, size, usage));
        memory = a.allocate(a.device.getBufferMemoryRequirements(*buffer),
                            vk::MemoryPropertyFlagBits::eHostVisible | vk::MemoryPropertyFlagBits::eHostCoherent);
        a.device.bindBufferMemory(*buffer, *memory, 0);
    }
};

struct Target {
    vk::UniqueDeviceMemory memory;
    vk::UniqueImage image;
    vk::UniqueImageView view;

    Target() = default;
    Target(const Allocator& a, vk::Extent3D extent, Format format,
           vk::ImageUsageFlags usage, vk::ImageAspectFlags aspect) {
        image = a.device.createImageUnique(vk::ImageCreateInfo(
            {}, vk::ImageType::e2D, format, extent, 1, 1, vk::SampleCountFlagBits::e1,
            vk::ImageTiling::eOptimal, usage));
        memory = a.allocate(a.device.getImageMemoryRequirements(*image), {});
        a.device.bindImageMemory(*image, *memory, 0);
        view = a.device.createImageViewUnique(vk::ImageViewCreateInfo(
            {}, *image, vk::ImageViewType::e2D, format, {}, vk::ImageSubresourceRange(aspect, 0, 1, 0, 1)));
    }
};

inline vk::UniqueRenderPass renderPass(vk::Device device, Format depthFormat) {
    using Load = vk::AttachmentLoadOp;
    using Store = vk::AttachmentStoreOp;
    constexpr auto samples = vk::SampleCountFlagBits::e1;
    const vk::AttachmentDescription attachments[] = {
        {{}, colorFormat, samples, Load::eClear, Store::eStore, Load::eDontCare, Store::eDontCare,
         Layout::eUndefined, Layout::eTransferSrcOptimal},
        {{}, depthFormat, samples, Load::eClear, Store::eDontCare, Load::eDontCare, Store::eDontCare,
         Layout::eUndefined, Layout::eDepthStencilAttachmentOptimal}
    };
    const vk::AttachmentReference color(0, Layout::eColorAttachmentOptimal);
    const vk::AttachmentReference depth(1, Layout::eDepthStencilAttachmentOptimal);
    const vk::SubpassDescription subpass({}, vk::PipelineBindPoint::eGraphics, 0, nullptr,
                                         1, &color, nullptr, &depth);
    const vk::SubpassDependency readback(0, VK_SUBPASS_EXTERNAL, Stage::eColorAttachmentOutput,
                                         Stage::eTransfer, Access::eColorAttachmentWrite, Access::eTransferRead);
    return device.createRenderPassUnique(vk::RenderPassCreateInfo({}, 2, attachments, 1, &subpass, 1, &readback));
}

template<bool Headless>
vk::UniquePipeline graphics(vk::Device device, const Frame<Headless>& f, vk::RenderPass pass,
                            vk::PipelineLayout layout, const vk::Rect2D& area) {
    const auto vert = device.createShaderModuleUnique(vk::ShaderModuleCreateInfo({}, f.vertBytes, f.vert.data()));
    const auto frag = device.createShaderModuleUnique(vk::ShaderModuleCreateInfo({}, f.fragBytes, f.frag.data()));
    const vk::PipelineShaderStageCreateInfo stages[] = {
        {{}, Shader::eVertex, *vert, "main"}, {{}, Shader::eFragment, *frag, "main"}
    };
    const vk::VertexInputBindingDescription binding(0, 24, vk::VertexInputRate::eVertex);
    const vk::VertexInputAttributeDescription attributes[] = {
        {0, 0, Format::eR32G32B32Sfloat, 0}, {1, 0, Format::eR32G32B32Sfloat, 12}
    };
    const vk::PipelineVertexInputStateCreateInfo inputs({}, 1, &binding, 2, attributes);
    const vk::PipelineInputAssemblyStateCreateInfo assembly({}, vk::PrimitiveTopology::eTriangleList);
    const vk::Viewport viewport(0, 0, static_cast<float>(f.width), static_cast<float>(f.height), 0, 1);
    const vk::PipelineViewportStateCreateInfo view({}, 1, &viewport, 1, &area);
    vk::PipelineRasterizationStateCreateInfo raster;
    raster.lineWidth = 1;
    raster.frontFace = Headless ? vk::FrontFace::eClockwise : vk::FrontFace::eCounterClockwise;
    if (Headless) raster.cullMode = vk::CullModeFlagBits::eBack;
    const vk::PipelineDepthStencilStateCreateInfo depth({}, true, true, vk::CompareOp::eLessOrEqual);
    const vk::PipelineMultisampleStateCreateInfo samples({}, vk::SampleCountFlagBits::e1);
    vk::PipelineColorBlendAttachmentState write;
    using Channel = vk::ColorComponentFlagBits;
    write.colorWriteMask = Channel::eR | Channel::eG | Channel::eB | Channel::eA;
    const vk::PipelineColorBlendStateCreateInfo blend({}, false, vk::LogicOp::eCopy, 1, &write);
    const vk::GraphicsPipelineCreateInfo info({}, 2, stages, &inputs, &assembly, nullptr,
                                              &view, &raster, &samples, &depth, &blend, nullptr, layout, pass);
    auto result = device.createGraphicsPipelineUnique({}, info);
    if (result.result != vk::Result::eSuccess) throw std::runtime_error("pipeline creation failed");
    return std::move(result.value);
}

template<bool Headless>
struct Resources {
    vk::UniqueInstance instance;
    vk::UniqueDevice device;
    vk::Queue queue;
    vk::Rect2D area;
    vk::Extent3D extent;
    Target color, depth;
    vk::UniqueRenderPass pass;
    vk::UniqueFramebuffer fb;
    Buffer inputs, output;
    vk::UniqueDescriptorSetLayout setLayout;
    vk::UniqueDescriptorPool pool;
    vk::DescriptorSet set;
    vk::UniquePipelineLayout layout;
    vk::UniquePipeline pipeline;
    vk::UniqueCommandPool commands;
    vk::CommandBuffer cmd;
    static constexpr vk::DeviceSize vertexOffset = Headless ? 0 : sizeof(Frame<Headless>::matrices);
    static constexpr vk::DeviceSize indexOffset = vertexOffset + sizeof(Frame<Headless>::vertices);

    void setup(const Frame<Headless>& f);
    void execute(const Frame<Headless>& f);
};

template<bool Headless>
void checkDraw(const Frame<Headless>& f) {
    if (std::any_of(f.counts.begin(), f.counts.end(), [](uint32_t n) { return n != 0 && n != 3; }) ||
        !std::all_of(f.clear.begin(), f.clear.end(), [](float v) { return std::isfinite(v); }))
        throw std::runtime_error("invalid draw count or clear color");
}

template<bool Headless>
void draw(const Frame<Headless>& f) {
    checkDraw(f);
    Resources<Headless> gpu;
    gpu.setup(f);
    gpu.execute(f);
}
} // namespace indexed

// Export to init.cpp
namespace indexed {
template<bool Headless>
void Resources<Headless>::setup(const Frame<Headless>& f) {
    if (!f.width || !f.height || f.width > 4096 || f.height > 4096 ||
        *std::max_element(f.indices.begin(), f.indices.end()) >= 3)
        throw std::runtime_error("invalid triangle dimensions or indices");
    if (f.vertBytes != sizeof(f.vert) || f.fragBytes != sizeof(f.frag) ||
        f.vert[0] != 0x07230203 || f.frag[0] != 0x07230203)
        throw std::runtime_error("invalid triangle shader header");
    auto finite = [](const auto& a) {
        return std::all_of(a.begin(), a.end(), [](float v) { return std::isfinite(v); });
    };
    if (!finite(f.vertices) || !finite(f.matrices))
        throw std::runtime_error("nonfinite triangle input");

    instance = vk::createInstanceUnique(vk::InstanceCreateInfo{});
    const auto devices = instance->enumeratePhysicalDevices();
    if (devices.empty()) throw std::runtime_error("no Vulkan device");
    const auto physical = devices.front();
    const auto families = physical.getQueueFamilyProperties();
    const auto it = std::find_if(families.begin(), families.end(), [](const auto& q) {
        return q.queueCount && (q.queueFlags & vk::QueueFlagBits::eGraphics);
    });
    if (it == families.end()) throw std::runtime_error("no graphics queue");
    const uint32_t family = static_cast<uint32_t>(it - families.begin());
    const float priority = 1;
    const vk::DeviceQueueCreateInfo queueInfo({}, family, 1, &priority);
    device = physical.createDeviceUnique(vk::DeviceCreateInfo({}, 1, &queueInfo));
    queue = device->getQueue(family, 0);
    const Allocator a{*device, physical.getMemoryProperties()};

    area = vk::Rect2D({0, 0}, {f.width, f.height});
    extent = vk::Extent3D(f.width, f.height, 1);
    const uint32_t n = f.width * f.height * 4;
    using ImageUsage = vk::ImageUsageFlagBits;
    color = Target(a, extent, colorFormat, ImageUsage::eColorAttachment | ImageUsage::eTransferSrc, Aspect::eColor);
    auto depthFormat = Format::eD32SfloatS8Uint;
    vk::ImageAspectFlags aspect = Aspect::eDepth | Aspect::eStencil;
    if (!(physical.getFormatProperties(depthFormat).optimalTilingFeatures &
          vk::FormatFeatureFlagBits::eDepthStencilAttachment)) {
        depthFormat = Format::eD32Sfloat;
        aspect = Aspect::eDepth;
    }
    depth = Target(a, extent, depthFormat, ImageUsage::eDepthStencilAttachment, aspect);
    pass = renderPass(*device, depthFormat);
    const vk::ImageView views[] = {*color.view, *depth.view};
    fb = device->createFramebufferUnique(vk::FramebufferCreateInfo({}, *pass, 2, views, f.width, f.height, 1));

    // Binding the uniform block at offset zero satisfies any UBO alignment.
    constexpr vk::DeviceSize size = indexOffset + sizeof(f.indices);
    inputs = Buffer(a, size, Usage::eUniformBuffer | Usage::eVertexBuffer | Usage::eIndexBuffer);
    output = Buffer(a, n, Usage::eTransferDst);
    auto ptr = static_cast<char*>(device->mapMemory(*inputs.memory, 0, size));
    if constexpr (!Headless) std::memcpy(ptr, f.matrices.data(), sizeof(f.matrices));
    std::memcpy(ptr + vertexOffset, f.vertices.data(), sizeof(f.vertices));
    std::memcpy(ptr + indexOffset, f.indices.data(), sizeof(f.indices));
    device->unmapMemory(*inputs.memory);

    // The headless application supplies one 4x4 push constant per draw,
    // while triangle binds one descriptor with all three matrices.
    if constexpr (Headless) {
        const vk::PushConstantRange mvp(Shader::eVertex, 0, 64);
        layout = device->createPipelineLayoutUnique(vk::PipelineLayoutCreateInfo({}, 0, nullptr, 1, &mvp));
    } else {
        constexpr auto ubo = vk::DescriptorType::eUniformBuffer;
        const vk::DescriptorSetLayoutBinding binding(0, ubo, 1, Shader::eVertex);
        setLayout = device->createDescriptorSetLayoutUnique(vk::DescriptorSetLayoutCreateInfo({}, 1, &binding));
        layout = device->createPipelineLayoutUnique(vk::PipelineLayoutCreateInfo({}, 1, &*setLayout));
        const vk::DescriptorPoolSize capacity(ubo, 1);
        pool = device->createDescriptorPoolUnique(vk::DescriptorPoolCreateInfo({}, 1, 1, &capacity));
        set = device->allocateDescriptorSets(vk::DescriptorSetAllocateInfo(*pool, 1, &*setLayout)).at(0);
        const vk::DescriptorBufferInfo info(*inputs.buffer, 0, sizeof(f.matrices));
        device->updateDescriptorSets(vk::WriteDescriptorSet(set, 0, 0, 1, ubo, nullptr, &info), {});
    }
    pipeline = graphics(*device, f, *pass, *layout, area);

    commands = device->createCommandPoolUnique(vk::CommandPoolCreateInfo({}, family));
    cmd = device->allocateCommandBuffers(
        vk::CommandBufferAllocateInfo(*commands, vk::CommandBufferLevel::ePrimary, 1)).at(0);
}
} // namespace indexed

// Export to roi.cpp
namespace indexed {
template<bool Headless>
void Resources<Headless>::execute(const Frame<Headless>& f) {
    checkDraw(f);
    const uint32_t n = extent.width * extent.height * 4;
    device->resetCommandPool(*commands);
    const vk::ClearValue clears[] = {vk::ClearColorValue(f.clear), vk::ClearDepthStencilValue(1, 0)};
    cmd.begin(vk::CommandBufferBeginInfo{});
    cmd.beginRenderPass(vk::RenderPassBeginInfo(*pass, *fb, area, 2, clears), vk::SubpassContents::eInline);
    cmd.bindPipeline(vk::PipelineBindPoint::eGraphics, *pipeline);
    if constexpr (!Headless)
        cmd.bindDescriptorSets(vk::PipelineBindPoint::eGraphics, *layout, 0, set, {});
    cmd.bindVertexBuffers(0, *inputs.buffer, vertexOffset);
    cmd.bindIndexBuffer(*inputs.buffer, indexOffset, vk::IndexType::eUint32);
    for (size_t i = 0; i < f.counts.size(); ++i) {
        if constexpr (Headless)
            cmd.pushConstants(*layout, Shader::eVertex, 0, 64, f.matrices.data() + 16 * i);
        cmd.drawIndexed(f.counts[i], 1, 0, 0, 0);
    }
    cmd.endRenderPass();
    const vk::BufferImageCopy region(0, 0, 0, vk::ImageSubresourceLayers(Aspect::eColor, 0, 0, 1), {}, extent);
    cmd.copyImageToBuffer(*color.image, Layout::eTransferSrcOptimal, *output.buffer, region);
    cmd.pipelineBarrier(Stage::eTransfer, Stage::eHost, {},
                        vk::MemoryBarrier(Access::eTransferWrite, Access::eHostRead), {}, {});
    cmd.end();
    queue.submit(vk::SubmitInfo(0, nullptr, nullptr, 1, &cmd));
    queue.waitIdle();

    const auto pixels = device->mapMemory(*output.memory, 0, n);
    std::cout.write(static_cast<const char*>(pixels), n);
    device->unmapMemory(*output.memory);
    if (!std::cout.flush()) throw std::runtime_error("image write failed");
}

} // namespace indexed
