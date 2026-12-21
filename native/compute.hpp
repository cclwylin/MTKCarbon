#pragma once
// One Vulkan compute dispatch, followed by a raw staging-buffer readback.
#include <vulkan/vulkan.hpp>
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace compute {
struct Work {
    uint32_t bytes, limit, x, y, z;
    std::vector<uint32_t> code, input;
};

inline void checkDimensions(size_t codeSize, uint32_t size, uint32_t limit, uint32_t x, uint32_t y, uint32_t z) {
    if (codeSize < 20 || codeSize > 65536 || codeSize % 4 ||
        !size || size > 16384 || size % 4 ||
        !limit || limit > size / 4 || !x || x > 4096 || y != 1 || z != 1)
        throw std::runtime_error("invalid compute dimensions");
}

struct Buffer {
    // Destruction order releases the bound buffer before freeing its memory.
    vk::UniqueDeviceMemory memory;
    vk::UniqueBuffer handle;

    Buffer() = default;
    Buffer(vk::Device device, const vk::PhysicalDeviceMemoryProperties& properties,
           uint32_t size, bool host) {
        auto usage = vk::BufferUsageFlagBits::eTransferSrc | vk::BufferUsageFlagBits::eTransferDst;
        if (!host) usage |= vk::BufferUsageFlagBits::eStorageBuffer;
        handle = device.createBufferUnique(vk::BufferCreateInfo({}, size, usage));
        const auto req = device.getBufferMemoryRequirements(*handle);
        const auto flags = host ? vk::MemoryPropertyFlagBits::eHostVisible |
                                  vk::MemoryPropertyFlagBits::eHostCoherent
                                : vk::MemoryPropertyFlags{};
        for (uint32_t i = 0; i < properties.memoryTypeCount; ++i) {
            if ((req.memoryTypeBits & (1u << i)) &&
                (properties.memoryTypes[i].propertyFlags & flags) == flags) {
                memory = device.allocateMemoryUnique(vk::MemoryAllocateInfo(req.size, i));
                device.bindBufferMemory(*handle, *memory, 0);
                return;
            }
        }
        throw std::runtime_error("no compatible buffer memory");
    }
};

struct Resources {
    vk::UniqueInstance instance;
    vk::UniqueDevice device;
    vk::Queue queue;
    Buffer staging, storage;
    vk::UniqueDescriptorSetLayout setLayout;
    vk::UniquePipelineLayout layout;
    vk::UniqueDescriptorPool descriptors;
    vk::DescriptorSet set;
    vk::UniquePipeline pipeline;
    vk::UniqueCommandPool pool;
    vk::CommandBuffer cmd;

    void setup(const Work& w);
    void execute(const Work& w);
};

// The native player runs once. Exported projects keep Resources across frames.
inline void run(const Work& w) {
    Resources gpu;
    gpu.setup(w);
    gpu.execute(w);
}
} // namespace compute

// Export to init.cpp
namespace compute {
void Resources::setup(const Work& w) {
    checkDimensions(w.code.size() * sizeof(uint32_t), w.bytes, w.limit, w.x, w.y, w.z);
    if (w.input.size() != w.bytes / sizeof(uint32_t) || w.code.front() != 0x07230203 ||
        *std::max_element(w.input.begin(), w.input.end()) > 65536)
        throw std::runtime_error("unsupported compute payload");
    instance = vk::createInstanceUnique(vk::InstanceCreateInfo{});
    auto devices = instance->enumeratePhysicalDevices();
    if (devices.empty()) throw std::runtime_error("no Vulkan device");
    const auto physical = devices.front();
    auto families = physical.getQueueFamilyProperties();
    auto it = std::find_if(families.begin(), families.end(), [](const auto& family) {
        return family.queueCount && (family.queueFlags & vk::QueueFlagBits::eCompute);
    });
    if (it == families.end()) throw std::runtime_error("no Vulkan compute queue");
    const uint32_t family = static_cast<uint32_t>(it - families.begin());
    const float priority = 1;
    const vk::DeviceQueueCreateInfo queueInfo({}, family, 1, &priority);
    device = physical.createDeviceUnique(vk::DeviceCreateInfo({}, 1, &queueInfo));
    queue = device->getQueue(family, 0);

    const auto props = physical.getMemoryProperties();
    staging = Buffer(*device, props, w.bytes, true);
    storage = Buffer(*device, props, w.bytes, false);

    constexpr auto compute = vk::ShaderStageFlagBits::eCompute;
    constexpr auto type = vk::DescriptorType::eStorageBuffer;
    const vk::DescriptorSetLayoutBinding binding(0, type, 1, compute);
    setLayout = device->createDescriptorSetLayoutUnique(
        vk::DescriptorSetLayoutCreateInfo({}, 1, &binding));
    layout = device->createPipelineLayoutUnique(
        vk::PipelineLayoutCreateInfo({}, 1, &*setLayout));
    const vk::DescriptorPoolSize capacity(type, 1);
    descriptors = device->createDescriptorPoolUnique(
        vk::DescriptorPoolCreateInfo({}, 1, 1, &capacity));
    set = device->allocateDescriptorSets(
        vk::DescriptorSetAllocateInfo(*descriptors, 1, &*setLayout)).at(0);
    const vk::DescriptorBufferInfo info(*storage.handle, 0, w.bytes);
    device->updateDescriptorSets(vk::WriteDescriptorSet(set, 0, 0, 1, type, nullptr, &info), {});

    const auto shader = device->createShaderModuleUnique(
        vk::ShaderModuleCreateInfo({}, w.code.size() * 4, w.code.data()));
    const vk::SpecializationMapEntry entry(0, 0, sizeof(w.limit));
    const vk::SpecializationInfo spec(1, &entry, sizeof(w.limit), &w.limit);
    const vk::PipelineShaderStageCreateInfo stage({}, compute, *shader, "main", &spec);
    auto result = device->createComputePipelineUnique(
        {}, vk::ComputePipelineCreateInfo({}, stage, *layout));
    if (result.result != vk::Result::eSuccess)
        throw std::runtime_error("cannot create compute pipeline");
    pipeline = std::move(result.value);

    pool = device->createCommandPoolUnique(vk::CommandPoolCreateInfo({}, family));
    cmd = device->allocateCommandBuffers(
        vk::CommandBufferAllocateInfo(*pool, vk::CommandBufferLevel::ePrimary, 1)).at(0);
}
} // namespace compute

// Export to roi.cpp
namespace compute {
void Resources::execute(const Work& w) {
    checkDimensions(w.code.size() * sizeof(uint32_t), w.bytes, w.limit, w.x, w.y, w.z);
    // Restore the input overwritten by the preceding dispatch's readback.
    void* mapped = device->mapMemory(*staging.memory, 0, w.bytes);
    std::memcpy(mapped, w.input.data(), w.bytes);
    device->unmapMemory(*staging.memory);
    device->resetCommandPool(*pool);
    // Both original submits were on one queue with CPU fence waits. Use a
    // single submit with explicit dependencies for the same buffer accesses.
    using Stage = vk::PipelineStageFlagBits;
    using Access = vk::AccessFlagBits;
    auto barrier = [&](vk::PipelineStageFlags src, Stage dst,
                       vk::AccessFlags before, vk::AccessFlags after) {
        cmd.pipelineBarrier(src, dst, {}, vk::MemoryBarrier(before, after), {}, {});
    };
    cmd.begin(vk::CommandBufferBeginInfo{});
    const vk::BufferCopy whole(0, 0, w.bytes);
    cmd.copyBuffer(*staging.handle, *storage.handle, whole);
    barrier(Stage::eTransfer, Stage::eComputeShader, Access::eTransferWrite,
            Access::eShaderRead | Access::eShaderWrite);
    cmd.bindPipeline(vk::PipelineBindPoint::eCompute, *pipeline);
    cmd.bindDescriptorSets(vk::PipelineBindPoint::eCompute, *layout, 0, set, {});
    cmd.dispatch(w.x, w.y, w.z);
    // Dispatch or specialization may cover only part of the storage range.
    barrier(Stage::eComputeShader | Stage::eTransfer, Stage::eTransfer,
            Access::eShaderWrite | Access::eTransferWrite, Access::eTransferRead);
    cmd.copyBuffer(*storage.handle, *staging.handle, whole);
    barrier(Stage::eTransfer, Stage::eHost, Access::eTransferWrite, Access::eHostRead);
    cmd.end();
    const vk::SubmitInfo submit(0, nullptr, nullptr, 1, &cmd);
    queue.submit(submit);
    queue.waitIdle();

    mapped = device->mapMemory(*staging.memory, 0, w.bytes);
    std::cout.write(static_cast<const char*>(mapped), w.bytes);
    device->unmapMemory(*staging.memory);
    if (!std::cout.flush()) throw std::runtime_error("cannot return compute result");
}
} // namespace compute
