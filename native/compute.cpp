// Vulkan 1.0 worker for compute.py. The front end validates the shader and
// complete call stream. Input: 6 little-endian u32s, SPIR-V, staging bytes.
// Only invoke on trusted input. Output: staging bytes after the dispatch.
#include <vulkan/vulkan.hpp>
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {
struct Work {
    uint32_t bytes, limit, x, y, z;
    std::vector<uint32_t> code, input;
};

void readBytes(void* ptr, size_t bytes) {
    if (!std::cin.read(static_cast<char*>(ptr), bytes))
        throw std::runtime_error("incomplete compute input");
}

Work readWork() {
    std::array<uint32_t, 6> header{};
    readBytes(header.data(), sizeof(header));
    const auto [codeSize, size, limit, x, y, z] = header;
    if (codeSize < 20 || codeSize > 65536 || codeSize % 4 ||
        !size || size > 16384 || size % 4 ||
        !limit || limit > size / 4 || !x || x > 4096 || y != 1 || z != 1)
        throw std::runtime_error("invalid compute dimensions");
    Work w{size, limit, x, y, z, std::vector<uint32_t>(codeSize / 4),
           std::vector<uint32_t>(size / 4)};
    readBytes(w.code.data(), codeSize);
    readBytes(w.input.data(), size);
    if (std::cin.peek() != EOF || w.code[0] != 0x07230203 ||
        *std::max_element(w.input.begin(), w.input.end()) > 65536)
        throw std::runtime_error("unsupported compute payload");
    return w;
}

struct Buffer {
    // Destruction order releases the bound buffer before freeing its memory.
    vk::UniqueDeviceMemory memory;
    vk::UniqueBuffer handle;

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

void run(const Work& w) {
    const auto instance = vk::createInstanceUnique(vk::InstanceCreateInfo{});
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
    const auto device = physical.createDeviceUnique(vk::DeviceCreateInfo({}, 1, &queueInfo));
    const auto queue = device->getQueue(family, 0);

    const auto props = physical.getMemoryProperties();
    const Buffer staging(*device, props, w.bytes, true);
    const Buffer storage(*device, props, w.bytes, false);
    void* mapped = device->mapMemory(*staging.memory, 0, w.bytes);
    std::memcpy(mapped, w.input.data(), w.bytes);
    device->unmapMemory(*staging.memory);

    constexpr auto compute = vk::ShaderStageFlagBits::eCompute;
    constexpr auto type = vk::DescriptorType::eStorageBuffer;
    const vk::DescriptorSetLayoutBinding binding(0, type, 1, compute);
    const auto setLayout = device->createDescriptorSetLayoutUnique(
        vk::DescriptorSetLayoutCreateInfo({}, 1, &binding));
    const auto layout = device->createPipelineLayoutUnique(
        vk::PipelineLayoutCreateInfo({}, 1, &*setLayout));
    const vk::DescriptorPoolSize capacity(type, 1);
    const auto descriptors = device->createDescriptorPoolUnique(
        vk::DescriptorPoolCreateInfo({}, 1, 1, &capacity));
    const auto set = device->allocateDescriptorSets(
        vk::DescriptorSetAllocateInfo(*descriptors, 1, &*setLayout)).at(0);
    const vk::DescriptorBufferInfo info(*storage.handle, 0, w.bytes);
    device->updateDescriptorSets(vk::WriteDescriptorSet(set, 0, 0, 1, type, nullptr, &info), {});

    const auto shader = device->createShaderModuleUnique(
        vk::ShaderModuleCreateInfo({}, w.code.size() * 4, w.code.data()));
    const vk::SpecializationMapEntry entry(0, 0, sizeof(w.limit));
    const vk::SpecializationInfo spec(1, &entry, sizeof(w.limit), &w.limit);
    const vk::PipelineShaderStageCreateInfo stage({}, compute, *shader, "main", &spec);
    const auto pipeline = device->createComputePipelineUnique(
        {}, vk::ComputePipelineCreateInfo({}, stage, *layout));
    if (pipeline.result != vk::Result::eSuccess)
        throw std::runtime_error("cannot create compute pipeline");

    const auto pool = device->createCommandPoolUnique(vk::CommandPoolCreateInfo({}, family));
    const auto cmd = device->allocateCommandBuffers(
        vk::CommandBufferAllocateInfo(*pool, vk::CommandBufferLevel::ePrimary, 1)).at(0);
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
    cmd.bindPipeline(vk::PipelineBindPoint::eCompute, *pipeline.value);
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
    if (!std::cout) throw std::runtime_error("cannot return compute result");
}
} // namespace

int main() {
    try {
        run(readWork());
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
