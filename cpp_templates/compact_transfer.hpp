#pragma once
// Vulkan 1.0, one queue, tightly packed readback on standard output.
#include "project.hpp"
#include <vulkan/vulkan.hpp>
#include <optional>
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>

struct Buffer {
    vk::UniqueDeviceMemory memory;
    vk::UniqueBuffer handle;
    VkDeviceSize bytes;

    VkBuffer range(VkDeviceSize offset, VkDeviceSize size, bool aligned = false) const {
        if (!size || offset > bytes || size > bytes - offset || (aligned && ((offset | size) & 3)))
            throw std::runtime_error("invalid buffer range");
        return *handle;
    }
};

struct Transfers {
    vk::UniqueInstance instance = vk::createInstanceUnique(vk::InstanceCreateInfo{});
    vk::PhysicalDevice physical = instance->enumeratePhysicalDevices().at(0);
    vk::UniqueDevice device;
    vk::Queue queue;
    vk::UniqueCommandPool pool;
    vk::CommandBuffer cmd;
    std::vector<Buffer> buffers;
    VkDeviceSize total = 0;
    unsigned pending = 0;

    explicit Transfers(vk::QueueFlags accepted) {
        const auto families = physical.getQueueFamilyProperties();
        const auto it = std::find_if(families.begin(), families.end(), [accepted](const auto& q) {
            return q.queueCount && (q.queueFlags & accepted);
        });
        if (it == families.end()) throw std::runtime_error("no compatible queue");
        const uint32_t family = static_cast<uint32_t>(it - families.begin());
        const float priority = 1.0f;
        const vk::DeviceQueueCreateInfo q({}, family, 1, &priority);
        device = physical.createDeviceUnique(vk::DeviceCreateInfo({}, 1, &q));
        queue = device->getQueue(family, 0);
        pool = device->createCommandPoolUnique(vk::CommandPoolCreateInfo({}, family));
        cmd = device->allocateCommandBuffers(
            vk::CommandBufferAllocateInfo(*pool, vk::CommandBufferLevel::ePrimary, 1)).at(0);
    }

    vk::UniqueDeviceMemory allocate(vk::MemoryRequirements req, vk::MemoryPropertyFlags flags) const {
        const auto properties = physical.getMemoryProperties();
        for (uint32_t i = 0; i < properties.memoryTypeCount; ++i) {
            if ((req.memoryTypeBits & (1u << i)) && (properties.memoryTypes[i].propertyFlags & flags) == flags)
                return device->allocateMemoryUnique(vk::MemoryAllocateInfo(req.size, i));
        }
        throw std::runtime_error("no compatible memory type");
    }

    void addBuffer(VkDeviceSize bytes) {
        if (!bytes || bytes > (64u << 20) - total || buffers.size() >= 4096 ||
            buffers.size() >= physical.getProperties().limits.maxMemoryAllocationCount)
            throw std::runtime_error("invalid buffer allocation");
        total += bytes;
        using Usage = vk::BufferUsageFlagBits;
        using Props = vk::MemoryPropertyFlagBits;
        Buffer b;
        b.bytes = bytes;
        b.handle = device->createBufferUnique(vk::BufferCreateInfo({}, bytes, Usage::eTransferSrc | Usage::eTransferDst));
        b.memory = allocate(device->getBufferMemoryRequirements(*b.handle), Props::eHostVisible | Props::eHostCoherent);
        device->bindBufferMemory(*b.handle, *b.memory, 0);
        buffers.push_back(std::move(b));
    }

    // A region can read data before any writes. Restore the initial zeroes
    // even when the previous invocation left a nonzero result in the buffer.
    void resetBuffers() {
        for (const auto& b : buffers) {
            std::memset(device->mapMemory(*b.memory, 0, b.bytes), 0, b.bytes);
            device->unmapMemory(*b.memory);
        }
    }

    VkCommandBuffer begin() {
        if (!pending) cmd.begin(vk::CommandBufferBeginInfo(vk::CommandBufferUsageFlagBits::eOneTimeSubmit));
        return cmd;
    }

    void submit() {
        if (!pending) return;
        cmd.end();
        queue.submit(vk::SubmitInfo(0, nullptr, nullptr, 1, &cmd));
        queue.waitIdle();
        device->resetCommandPool(*pool);
        pending = 0;
    }

    void barrier() {
        using Stage = vk::PipelineStageFlagBits;
        using Access = vk::AccessFlagBits;
        cmd.pipelineBarrier(Stage::eTransfer, Stage::eTransfer | Stage::eHost, {},
            vk::MemoryBarrier(Access::eTransferWrite, Access::eTransferWrite | Access::eTransferRead | Access::eHostRead),
            {}, {});
        // Bound driver storage for inline vkCmdUpdateBuffer data.
        if (++pending == 128) submit();
    }

    void hostWrite(const Buffer& b, VkDeviceSize offset, VkDeviceSize size, const void* data) {
        b.range(offset, size);
        submit();
        auto dst = static_cast<unsigned char*>(device->mapMemory(*b.memory, 0, b.bytes));
        std::memcpy(dst + offset, data, size);
        device->unmapMemory(*b.memory);
    }

    void readback() {
        submit();
        for (const auto& b : buffers) {
            auto src = static_cast<const char*>(device->mapMemory(*b.memory, 0, b.bytes));
            std::cout.write(src, b.bytes);
            device->unmapMemory(*b.memory);
        }
        if (!std::cout.flush()) throw std::runtime_error("readback write failed");
    }
};

struct Uploads {
    std::ifstream file{"uploads.bin", std::ios::binary};
    std::array<uint32_t, 16384> words;
    const void* read(std::streamoff offset, VkDeviceSize size) {
        if (!size || size > sizeof(words) || !file.seekg(offset) ||
            !file.read(reinterpret_cast<char*>(words.data()), size))
            throw std::runtime_error("invalid or missing uploads.bin data");
        return words.data();
    }
};
