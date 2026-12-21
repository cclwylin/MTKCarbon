// Carbon 0.17 describes template data as (type, count) pairs followed by packed
// values. Offsets and strides are host-side metadata, not wire padding.
#pragma once
#include <unordered_map>
#include <utility>
#include <vector>
#include <vulkan/vulkan.h>

struct PushTemplates {
    static_assert(sizeof(VkDescriptorBufferInfo) == 24 && sizeof(VkDescriptorImageInfo) == 24);
    struct Layout {
        VkPipelineLayout pipeline;
        uint32_t set;
        std::vector<VkDescriptorUpdateTemplateEntry> entries;

        size_t size() const {
            const auto &last = entries.back();
            return last.offset + last.stride * last.descriptorCount;
        }
    };
    std::unordered_map<VkDescriptorUpdateTemplate, Layout> layouts;

    static bool buffer(VkDescriptorType type) {
        return type == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER || type == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER ||
               type == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC || type == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC;
    }

    static size_t elementSize(VkDescriptorType type) {
        if (buffer(type))
            return sizeof(VkDescriptorBufferInfo);
        switch (type) {
        case VK_DESCRIPTOR_TYPE_INLINE_UNIFORM_BLOCK:
            return 1;
        case VK_DESCRIPTOR_TYPE_SAMPLER:
        case VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER:
        case VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE:
        case VK_DESCRIPTOR_TYPE_STORAGE_IMAGE:
        case VK_DESCRIPTOR_TYPE_INPUT_ATTACHMENT:
            return sizeof(VkDescriptorImageInfo);
        case VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER:
        case VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER:
            return sizeof(VkBufferView);
        case VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR:
            return sizeof(VkAccelerationStructureKHR);
        default:
            return 0;
        }
    }

    static bool supported(const VkDescriptorUpdateTemplateCreateInfo *ci) {
        if (!ci || ci->sType != VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO ||
            ci->pNext || ci->flags || !ci->descriptorUpdateEntryCount ||
            !ci->pDescriptorUpdateEntries)
            return false;
        // Descriptor-set templates can address individual array elements in
        // sparse bindings. Push templates retain the stricter original limits.
        const bool set = ci->templateType == VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_DESCRIPTOR_SET;
        if (set) {
            if (!ci->descriptorSetLayout || ci->descriptorUpdateEntryCount > 4096)
                return false;
        } else if (ci->templateType != VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS ||
            ci->descriptorUpdateEntryCount > 32 ||
            !ci->pipelineLayout || ci->set >= 32 ||
            (ci->pipelineBindPoint != VK_PIPELINE_BIND_POINT_COMPUTE &&
             ci->pipelineBindPoint != VK_PIPELINE_BIND_POINT_GRAPHICS &&
             ci->pipelineBindPoint != VK_PIPELINE_BIND_POINT_RAY_TRACING_KHR))
            return false;
        // Accept only ordered, nonoverlapping, naturally packed arrays. The
        // template may leave gaps between bindings. Never copy those gaps.
        size_t end = 0;
        uint32_t count = 0;
        for (uint32_t i = 0; i < ci->descriptorUpdateEntryCount; ++i) {
            const auto &e = ci->pDescriptorUpdateEntries[i];
            auto size = elementSize(e.descriptorType);
            const bool bytes = e.descriptorType == VK_DESCRIPTOR_TYPE_INLINE_UNIFORM_BLOCK;
            if (!size || !e.descriptorCount || e.offset < end ||
                e.dstArrayElement > UINT32_MAX - e.descriptorCount)
                return false;
            if (!set && (bytes || e.descriptorType == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC ||
                         e.descriptorType == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC ||
                         e.dstBinding != i || e.dstArrayElement || e.descriptorCount > 32 - count))
                return false;
            if (bytes) {
                // Inline offsets, destinations and lengths are all in bytes.
                if ((e.offset | e.dstArrayElement | e.descriptorCount) % 4 || e.stride > 1)
                    return false;
            } else if (e.offset % 8 || (e.stride != size && !(e.descriptorCount == 1 && !e.stride))) {
                return false;
            }
            const size_t limit = set ? (4u << 20) : 65536;
            if (e.offset >= limit || e.descriptorCount > (limit - e.offset) / size)
                return false;
            count += e.descriptorCount;
            end = e.offset + size * e.descriptorCount;
        }
        return true;
    }

    void remember(VkDescriptorUpdateTemplate handle, const VkDescriptorUpdateTemplateCreateInfo *ci) {
        auto first = ci->pDescriptorUpdateEntries;
        const bool push = ci->templateType == VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS;
        // For a descriptor-set update the pipeline and set fields are ignored.
        Layout info{push ? ci->pipelineLayout : VK_NULL_HANDLE, push ? ci->set : 0,
                    {first, first + ci->descriptorUpdateEntryCount}};
        // Zero stride is valid for singleton and inline data. Keep the original creation
        // record intact but use its actual element width for packing and replay.
        for (auto &entry : info.entries)
            if (!entry.stride)
                entry.stride = elementSize(entry.descriptorType);
        layouts[handle] = std::move(info);
    }
    const Layout *findSet(VkDescriptorUpdateTemplate handle) const {
        auto it = layouts.find(handle);
        return it == layouts.end() || it->second.pipeline ? nullptr : &it->second;
    }
    const Layout *find(VkDescriptorUpdateTemplate handle, VkPipelineLayout layout, uint32_t set) const {
        auto it = layouts.find(handle);
        if (!layout || it == layouts.end() || it->second.pipeline != layout || it->second.set != set)
            return nullptr;
        return &it->second;
    }
};
