// Test the immutable-sampler proof independently of the Vulkan loader.
#include "../native/immutable_samplers.hpp"
#include <cassert>

int main() {
    SamplerBindings state;
    auto device = reinterpret_cast<VkDevice>(1);
    auto layout = reinterpret_cast<VkDescriptorSetLayout>(2);
    auto pool = reinterpret_cast<VkDescriptorPool>(3);
    auto set = reinterpret_cast<VkDescriptorSet>(4);
    VkSampler samplers[] = {reinterpret_cast<VkSampler>(5), reinterpret_cast<VkSampler>(6)};
    VkDescriptorSetLayoutBinding bindings[] = {
        {7, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 2, VK_SHADER_STAGE_FRAGMENT_BIT, samplers},
        {8, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 2, VK_SHADER_STAGE_FRAGMENT_BIT, nullptr},
        {9, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 2, VK_SHADER_STAGE_FRAGMENT_BIT, samplers}};
    VkDescriptorSetLayoutCreateInfo ci{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                        nullptr, 0, 3, bindings};
    VkDescriptorSetAllocateInfo ai{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, nullptr, pool, 1, &layout};
    VkWriteDescriptorSet write{};
    write.dstSet = set;
    write.dstBinding = 7;
    write.descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    write.descriptorCount = 2;
    auto &slots = state.devices[device];
    slots.create(layout, ci);
    slots.allocate(ai, &set);
    // dstSet of a push descriptor write cannot prove immutability.
    assert(!state.ignoresSampler(write));
    state.updating = &state.devices[reinterpret_cast<VkDevice>(10)];
    assert(!state.ignoresSampler(write));
    state.updating = &slots;
    assert(state.ignoresSampler(write));
    write.dstArrayElement = 1;
    assert(!state.ignoresSampler(write));
    write.descriptorCount = 1;
    assert(state.ignoresSampler(write));
    write.descriptorCount = UINT32_MAX;
    assert(!state.ignoresSampler(write));
    write.descriptorCount = 1;
    for (auto binding : {8u, 9u, 10u}) {
        write.dstBinding = binding;
        assert(!state.ignoresSampler(write));
    }
    write.dstBinding = 7;
    for (auto type : {VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
                      VK_DESCRIPTOR_TYPE_INPUT_ATTACHMENT}) {
        write.descriptorType = type;
        assert(state.ignoresSampler(write));
        state.updating = nullptr;
        assert(state.ignoresSampler(write));
        state.updating = &slots;
    }
    write.descriptorType = VK_DESCRIPTOR_TYPE_SAMPLER;
    assert(!state.ignoresSampler(write));
    write.descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;

    // Existing sets retain the snapshot even if a layout handle is recycled.
    slots.layouts.erase(layout);
    bindings[0].pImmutableSamplers = nullptr;
    slots.create(layout, ci);
    assert(state.ignoresSampler(write));
    slots.allocate(ai, &set);
    assert(!state.ignoresSampler(write));
    bindings[0].pImmutableSamplers = samplers;
    slots.create(layout, ci);
    slots.allocate(ai, &set);
    slots.reset(reinterpret_cast<VkDescriptorPool>(11));
    assert(state.ignoresSampler(write));
    slots.reset(pool);
    assert(!state.ignoresSampler(write));
    slots.allocate(ai, &set);
    assert(state.ignoresSampler(write));
    slots.free(1, &set);
    assert(!state.ignoresSampler(write));
}
