// Carbon 0.17 Vulkan 1.4 push templates. Only this packed shape has been
// verified against vendor traces. Never use arbitrary offsets into pData.
#pragma once
#include <unordered_map>
#include <vulkan/vulkan.h>

struct PushTemplates {
    static_assert(sizeof(VkDescriptorBufferInfo) == 24);
    static constexpr uint32_t prefix[] = {2, 0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 2};
    std::unordered_map<VkDescriptorUpdateTemplate, VkPipelineLayout> layouts;

    static bool supported(const VkDescriptorUpdateTemplateCreateInfo *ci) {
        if (!ci || ci->sType != VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO ||
            ci->pNext || ci->flags || ci->descriptorUpdateEntryCount != 1 ||
            !ci->pDescriptorUpdateEntries ||
            ci->templateType != VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS ||
            ci->pipelineBindPoint != VK_PIPELINE_BIND_POINT_COMPUTE || !ci->pipelineLayout || ci->set)
            return false;
        const auto &entry = ci->pDescriptorUpdateEntries[0];
        return !entry.dstBinding && !entry.dstArrayElement && entry.descriptorCount == 2 &&
               entry.descriptorType == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER &&
               !entry.offset && entry.stride == sizeof(VkDescriptorBufferInfo);
    }
    bool matches(VkDescriptorUpdateTemplate handle, VkPipelineLayout layout, uint32_t set) const {
        auto it = layouts.find(handle);
        return !set && it != layouts.end() && it->second == layout;
    }
};
