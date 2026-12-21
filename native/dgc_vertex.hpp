// A raw device address in VkBindVertexBufferIndirectCommandEXT is not
// relocated by PVRCarbon 0.17. For a single host-written sequence we can
// record its fixed vertex binding by handle and leave the draw indirect.
// Never dereference a device address or modify the application's commands.
#pragma once
#include <vulkan/vulkan.h>
#include <cstring>
#include <unordered_map>

struct DgcVertex {
    using Vertex = VkBindVertexBufferIndirectCommandEXT;
    static constexpr uint32_t stride = sizeof(Vertex) + sizeof(VkDrawIndirectCommand);
    static constexpr auto stages = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT;
    struct Buffer {
        VkDeviceSize size;
        bool sparse;
        VkDeviceAddress address = 0;
        VkDeviceMemory memory = VK_NULL_HANDLE;
        Vertex fixed{};
    };
    struct Binding {
        uint32_t unit;
        VkBuffer buffer;
        VkDeviceSize offset, size, stride;
    };
    std::unordered_map<VkBuffer, Buffer> buffers;
    std::unordered_map<VkIndirectCommandsLayoutEXT, uint32_t> layouts;

    void created(VkBuffer handle, const VkBufferCreateInfo &info) {
        // Restrict the input to a standalone indirect buffer which cannot
        // be populated by a transfer or a storage-buffer shader.
        if (info.pNext || !(info.usage & VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT))
            return;
        const bool sparse = (info.flags & VK_BUFFER_CREATE_SPARSE_BINDING_BIT) &&
                            (info.usage & VK_BUFFER_USAGE_VERTEX_BUFFER_BIT);
        if (sparse || (!info.flags && info.size == stride &&
                       info.usage == (VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT |
                                      VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT)))
            buffers.emplace(handle, Buffer{info.size, sparse});
    }
    void bound(VkBuffer buffer, VkDeviceMemory memory, VkDeviceSize offset) {
        auto it = buffers.find(buffer);
        if (it != buffers.end() && !offset && !it->second.sparse)
            it->second.memory = memory;
    }
    void queried(VkBuffer buffer, VkDeviceAddress address) {
        auto it = buffers.find(buffer);
        if (it != buffers.end())
            it->second.address = address;
    }
    bool split(VkIndirectCommandsLayoutEXT layout, VkIndirectCommandsLayoutCreateInfoEXT &info) {
        auto tokens = info.pTokens;
        if (info.pNext || info.flags || !info.pipelineLayout || info.shaderStages != stages ||
            info.indirectStride != stride || info.tokenCount != 2 || !tokens ||
            tokens[0].pNext || tokens[1].pNext ||
            tokens[0].sType != VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_TOKEN_EXT ||
            tokens[1].sType != VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_TOKEN_EXT ||
            tokens[0].type != VK_INDIRECT_COMMANDS_TOKEN_TYPE_VERTEX_BUFFER_EXT ||
            tokens[0].offset || !tokens[0].data.pVertexBuffer ||
            tokens[0].data.pVertexBuffer->vertexBindingUnit >= 16 ||
            tokens[1].type != VK_INDIRECT_COMMANDS_TOKEN_TYPE_DRAW_EXT ||
            tokens[1].offset != sizeof(Vertex))
            return false;
        for (const auto &item : buffers) {
            if (item.second.sparse) {
                layouts[layout] = tokens[0].data.pVertexBuffer->vertexBindingUnit;
                // Retain the draw token's original offset, stride and data.
                info.tokenCount = 1;
                info.pTokens = tokens + 1;
                return true;
            }
        }
        return false;
    }
    template<class Maps>
    static const unsigned char *host(const Buffer &b, const Maps &maps) {
        auto m = maps.find(b.memory);
        if (!b.memory || m == maps.end() || m->second.offset ||
            m->second.snapshot.size() != stride)
            return nullptr;
        return m->second.address;
    }
    template<class Maps>
    bool resolve(const VkGeneratedCommandsInfoEXT &info, const Maps &maps, Binding &out) {
        auto layout = layouts.find(info.indirectCommandsLayout);
        if (layout == layouts.end() || info.shaderStages != stages || info.indirectExecutionSet ||
            info.maxSequenceCount != 1 || info.sequenceCountAddress ||
            info.indirectAddressSize != stride || !info.indirectAddress)
            return false;
        Buffer *input = nullptr;
        for (auto &item : buffers) {
            if (!item.second.sparse && item.second.address == info.indirectAddress) {
                if (input) return false;
                input = &item.second;
            }
        }
        if (!input) return false;
        const auto *bytes = host(*input, maps);
        if (!bytes) return false;
        Vertex vertex;
        std::memcpy(&vertex, bytes, sizeof(vertex));
        if (!vertex.bufferAddress || !vertex.size ||
            (input->fixed.bufferAddress && std::memcmp(&input->fixed, bytes, sizeof(vertex))))
            return false;
        VkBuffer match = VK_NULL_HANDLE;
        for (const auto &item : buffers) {
            const auto &b = item.second;
            if (!b.sparse || !b.address || b.address != vertex.bufferAddress)
                continue;
            if (match || vertex.size > b.size) return false;
            match = item.first;
        }
        if (!match) return false;
        input->fixed = vertex;
        out = {layout->second, match, 0, vertex.size, vertex.stride};
        return true;
    }
    template<class Maps> bool unchanged(const Maps &maps) const {
        // A host write between command recording and submission can change
        // the draw parameters, but invalidates a baked-in vertex binding.
        for (const auto &item : buffers) {
            const auto &b = item.second;
            if (!b.fixed.bufferAddress) continue;
            const auto *bytes = host(b, maps);
            if (!bytes || std::memcmp(&b.fixed, bytes, sizeof(Vertex))) return false;
        }
        return true;
    }
};
