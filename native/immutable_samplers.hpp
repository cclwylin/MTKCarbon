// A combined image sampler write ignores the sampler when the destination
// binding owns immutable samplers. Keep the proof even after layout destruction.
#pragma once
#include <unordered_map>
#include <vulkan/vulkan.h>

struct ImmutableSamplers {
    using Bindings = std::unordered_map<uint32_t, uint32_t>;
    struct Set {
        VkDescriptorPool pool;
        Bindings bindings;
    };
    std::unordered_map<VkDescriptorSetLayout, Bindings> layouts;
    std::unordered_map<VkDescriptorSet, Set> sets;

    void create(VkDescriptorSetLayout layout, const VkDescriptorSetLayoutCreateInfo &ci) {
        layouts.erase(layout);
        for (uint32_t i = 0; i < ci.bindingCount; ++i) {
            const auto &b = ci.pBindings[i];
            if (b.descriptorType == VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER &&
                b.descriptorCount && b.pImmutableSamplers)
                layouts[layout][b.binding] = b.descriptorCount;
        }
    }

    void allocate(const VkDescriptorSetAllocateInfo &ai, const VkDescriptorSet *handles) {
        for (uint32_t i = 0; i < ai.descriptorSetCount; ++i) {
            sets.erase(handles[i]);
            auto it = layouts.find(ai.pSetLayouts[i]);
            if (it != layouts.end())
                sets.emplace(handles[i], Set{ai.descriptorPool, it->second});
        }
    }

    void free(uint32_t count, const VkDescriptorSet *handles) {
        for (uint32_t i = 0; i < count; ++i)
            sets.erase(handles[i]);
    }

    void reset(VkDescriptorPool pool) {
        for (auto it = sets.begin(); it != sets.end();) {
            if (it->second.pool == pool)
                it = sets.erase(it);
            else
                ++it;
        }
    }

    bool ignoresSampler(const VkWriteDescriptorSet &write) const {
        if (write.descriptorType != VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER || !write.descriptorCount)
            return false;
        auto set = sets.find(write.dstSet);
        if (set == sets.end())
            return false;
        const auto &bindings = set->second.bindings;
        auto it = bindings.find(write.dstBinding);
        return it != bindings.end() && write.dstArrayElement < it->second &&
               write.descriptorCount <= it->second - write.dstArrayElement;
    }
};

struct SamplerBindings {
    std::unordered_map<VkDevice, ImmutableSamplers> devices;
    // Only vkUpdateDescriptorSets has a meaningful dstSet. Push writes do not.
    const ImmutableSamplers *updating = nullptr;
    bool ignoresSampler(const VkWriteDescriptorSet &write) const {
        // VkDescriptorImageInfo::sampler is ignored for these descriptor
        // types even if a stale or non-handle value occupies the field.
        switch (write.descriptorType) {
        case VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE:
        case VK_DESCRIPTOR_TYPE_STORAGE_IMAGE:
        case VK_DESCRIPTOR_TYPE_INPUT_ATTACHMENT:
            return true;
        default:
            return updating && updating->ignoresSampler(write);
        }
    }
};
