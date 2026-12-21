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

    static size_t elementSize(VkDescriptorType type) {
        switch (type) {
        case VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER:
        case VK_DESCRIPTOR_TYPE_STORAGE_BUFFER:
            return sizeof(VkDescriptorBufferInfo);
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
            ci->descriptorUpdateEntryCount > 32 || !ci->pDescriptorUpdateEntries)
            return false;
        if (ci->templateType == VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_DESCRIPTOR_SET) {
            // This wire layout has been verified for a single AS handle.
            const auto &entry = ci->pDescriptorUpdateEntries[0];
            if (!ci->descriptorSetLayout || ci->descriptorUpdateEntryCount != 1 ||
                entry.descriptorType != VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR ||
                entry.descriptorCount != 1 || entry.offset)
                return false;
        } else if (ci->templateType != VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS ||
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
            if (!size || (e.stride != size && !(e.descriptorCount == 1 && !e.stride)) ||
                e.dstBinding != i || e.dstArrayElement ||
                !e.descriptorCount || e.descriptorCount > 32 - count || e.offset < end ||
                e.offset % 8 || e.offset > 65536 - size * e.descriptorCount)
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
        // Zero stride is valid for a singleton. Keep the original creation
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
