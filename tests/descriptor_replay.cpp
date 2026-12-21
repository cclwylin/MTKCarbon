// Exercise live descriptor relocation without passing trace tokens to Vulkan.
#include "../native/stream.hpp"
#include <array>
#include <cassert>

template <class F> static void rejects(F f) {
    try {
        f();
        assert(false);
    } catch (const std::runtime_error &) {
    }
}

// The template outlives the creation arrays. Each entry specifies a separate
// region of pData, even though Carbon serializes the values consecutively.
static void pushLayouts() {
    auto layout = reinterpret_cast<VkPipelineLayout>(1);
    auto handle = reinterpret_cast<VkDescriptorUpdateTemplate>(2);
    VkDescriptorUpdateTemplateEntry entries[] = {
        {0, 0, 1, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 0, 24},
        {1, 0, 2, VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, 552, 8},
        {2, 0, 3, VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER, 912, 8},
        {3, 0, 2, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1608, 24}};
    VkDescriptorUpdateTemplateCreateInfo ci{
        VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO, nullptr, 0, 4, entries,
        VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS, VK_NULL_HANDLE,
        VK_PIPELINE_BIND_POINT_RAY_TRACING_KHR, layout, 3};
    PushTemplates registry;
    assert(PushTemplates::supported(&ci));
    registry.remember(handle, &ci);
    assert(!registry.find(handle, layout, 0));
    assert(!registry.find(handle, VK_NULL_HANDLE, 3));
    assert(!registry.find(VK_NULL_HANDLE, layout, 3));

    auto &last = entries[3];
    auto original = last;
    last.offset = SIZE_MAX - 7;
    assert(!PushTemplates::supported(&ci));
    last.offset = 928; // overlaps the last texel buffer slot
    assert(!PushTemplates::supported(&ci));
    last.offset = 1609;
    assert(!PushTemplates::supported(&ci));
    last = original;
    last.stride = 8;
    assert(!PushTemplates::supported(&ci));
    last = original;
    last.descriptorCount = UINT32_MAX;
    assert(!PushTemplates::supported(&ci));
    last = original;
    last.descriptorType = VK_DESCRIPTOR_TYPE_INLINE_UNIFORM_BLOCK;
    assert(!PushTemplates::supported(&ci));

    auto saved = registry.find(handle, layout, 3);
    assert(saved && saved->size() == 1656 && saved->entries.size() == 4);
    assert(saved->entries[3].descriptorType == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER);
    registry.layouts.erase(handle);
    assert(!registry.find(handle, layout, 3));

    // Existing two-buffer captures use the same typed prefix and no gaps.
    entries[0] = {0, 0, 2, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 0, sizeof(VkDescriptorBufferInfo)};
    ci.descriptorUpdateEntryCount = 1;
    ci.pipelineBindPoint = VK_PIPELINE_BIND_POINT_COMPUTE;
    ci.set = 0;
    assert(PushTemplates::supported(&ci));
    registry.remember(handle, &ci);
    assert(registry.find(handle, layout, 0)->size() == 48);
    ci.templateType = VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_DESCRIPTOR_SET;
    assert(!PushTemplates::supported(&ci));
    // CTS descriptor_update.acceleration_structure uses zero stride for one
    // handle. The wire entry is unchanged. Host storage must still be 8 bytes.
    ci.descriptorSetLayout = reinterpret_cast<VkDescriptorSetLayout>(3);
    entries[0] = {0, 0, 1, VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, 0, 0};
    assert(PushTemplates::supported(&ci));
    registry.remember(handle, &ci);
    assert(!registry.find(handle, layout, 0));
    assert(!registry.find(handle, VK_NULL_HANDLE, 0));
    assert(registry.findSet(handle) && registry.findSet(handle)->size() == 8);
    assert(entries[0].stride == 0 && registry.findSet(handle)->entries[0].stride == 8);
    entries[0].descriptorCount = 2;
    assert(!PushTemplates::supported(&ci));
    // Sparse descriptor arrays and byte-sized inline uniform entries can
    // start at a nonzero binding. Never round the last four bytes down.
    entries[0] = {5, 4, 1, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC, 24, 0};
    entries[1] = {5, 7, 1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC, 48, 0};
    entries[2] = {8, 16, 4, VK_DESCRIPTOR_TYPE_INLINE_UNIFORM_BLOCK, 80, 0};
    ci.descriptorUpdateEntryCount = 3;
    assert(PushTemplates::supported(&ci));
    registry.remember(handle, &ci);
    assert(registry.findSet(handle)->size() == 84 && registry.findSet(handle)->entries[2].stride == 1);
    for (size_t off : {size_t(68), size_t(75), SIZE_MAX - 3}) {
        entries[2].offset = off;
        assert(!PushTemplates::supported(&ci));
    }
    entries[2].offset = 80;
    entries[2].descriptorCount = 3;
    assert(!PushTemplates::supported(&ci));
    entries[2].descriptorCount = 4;
    entries[2].dstArrayElement = UINT32_MAX - 3;
    assert(!PushTemplates::supported(&ci));
    entries[2].dstArrayElement = 2;
    assert(!PushTemplates::supported(&ci));
    ci.descriptorUpdateEntryCount = 4097;
    assert(!PushTemplates::supported(&ci));
    ci.descriptorUpdateEntryCount = 1;
    entries[0] = {0, 0, 2, VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, 0, 0};
    ci.templateType = VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS;
    assert(!PushTemplates::supported(&ci));
    entries[0].descriptorCount = 1;
    assert(PushTemplates::supported(&ci));
    registry.remember(handle, &ci);
    assert(!registry.findSet(handle) && registry.find(handle, layout, 0)->size() == 8);
    registry.layouts.erase(handle);
    assert(!registry.findSet(handle));
}

// Use a format count different from the plane count. The replay device's
// query determines the descriptor size, not the trace or an enum suffix.
static uint32_t formatCount = 3;
static VkResult formatStatus = VK_SUCCESS;
static VKAPI_ATTR VkResult VKAPI_CALL formatProperties(
    VkPhysicalDevice, const VkPhysicalDeviceImageFormatInfo2 *query, VkImageFormatProperties2 *out) {
    assert(query->format == VK_FORMAT_G8_B8R8_2PLANE_420_UNORM);
    assert(query->type == VK_IMAGE_TYPE_2D && query->usage == VK_IMAGE_USAGE_SAMPLED_BIT);
    auto *conversion = static_cast<VkSamplerYcbcrConversionImageFormatProperties *>(out->pNext);
    assert(conversion && conversion->sType == VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_IMAGE_FORMAT_PROPERTIES);
    conversion->combinedImageSamplerDescriptorCount = formatCount;
    return formatStatus;
}

extern "C" VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetInstanceProcAddr(VkInstance, const char *name) {
    assert(!std::strcmp(name, "vkGetPhysicalDeviceImageFormatProperties2"));
    return reinterpret_cast<PFN_vkVoidFunction>(formatProperties);
}

static void convertedSamplers() {
    Stream stream(__FILE__, "/dev/null");
    auto device = reinterpret_cast<VkDevice>(1);
    auto gpu = reinterpret_cast<VkPhysicalDevice>(2);
    stream.physicalDevices[device] = gpu;
    stream.instanceOf[Stream::U(gpu)] = reinterpret_cast<VkInstance>(3);
    auto &props = stream.descriptorProperties[device];
    props.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_BUFFER_PROPERTIES_EXT;
    props.combinedImageSamplerDescriptorSize = 256;
    VkDescriptorImageInfo image{};
    image.imageView = reinterpret_cast<VkImageView>(4);
    VkDescriptorGetInfoEXT descriptor{};
    descriptor.type = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    descriptor.data.pCombinedImageSampler = &image;
    auto check = [&](size_t size) { stream.checkDescriptorSize(device, descriptor, size); };
    check(256);
    rejects([&] { check(768); });
    VkSamplerYcbcrConversionInfo conversion{VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_INFO,
        nullptr, reinterpret_cast<VkSamplerYcbcrConversion>(5)};
    VkImageViewUsageCreateInfo usage{VK_STRUCTURE_TYPE_IMAGE_VIEW_USAGE_CREATE_INFO,
                                     &conversion, VK_IMAGE_USAGE_SAMPLED_BIT};
    VkImageViewCreateInfo info{};
    info.pNext = &usage;
    info.format = VK_FORMAT_G8_B8R8_2PLANE_420_UNORM;
    stream.rememberConversion(image.imageView, info);
    check(768);
    rejects([&] { check(512); });
    rejects([&] { check(256); });
    formatCount = 2;
    check(512);
    formatStatus = VK_ERROR_FORMAT_NOT_SUPPORTED;
    rejects([&] { check(512); });
    formatStatus = VK_SUCCESS;
    formatCount = 0;
    rejects([&] { check(256); });
    formatCount = UINT32_MAX;
    rejects([&] { check(256); });
    // Reusing a view handle without a conversion must restore the ordinary size.
    conversion.conversion = VK_NULL_HANDLE;
    stream.rememberConversion(image.imageView, info);
    check(256);
    assert(stream.convertedViews.empty());
    descriptor.data.pCombinedImageSampler = nullptr;
    check(256);
}

int main() {
    pushLayouts();
    convertedSamplers();
    using U = Stream::U;
    using Byte = Stream::Byte;
    Stream stream(__FILE__, "/dev/null");
    auto memory = reinterpret_cast<VkDeviceMemory>(1);
    auto other = reinterpret_cast<VkDeviceMemory>(2);
    std::array<Byte, 64> destination{}, second{};
    constexpr U token = 0x5000;
    stream.sizes[U(memory)] = stream.sizes[U(other)] = destination.size();
    stream.map(token, memory, 0, VK_WHOLE_SIZE, destination.data());
    stream.addresses.remember(0x1000, 0x8000, 128);
    std::array<U, 8> recorded{0x1008, 0x1010, 0x1020, 0x1030, 0x1040, 0x1050, 0x1060, 0x1070};
    // The generated bytes are opaque, including any integer which looks
    // like a recorded device address.
    std::array<U, 2> generated{0x1018, 0x2468};
    auto bytes = reinterpret_cast<const Byte *>(recorded.data());
    auto live = reinterpret_cast<const Byte *>(generated.data());
    auto write = [&](U ptr, U n = 16) { stream.writeDescriptor(ptr, n, bytes + 8, live); };
    auto update = [&](U offset, U n) {
        U header[]{token, offset, n};
        stream.code.resize(sizeof header + ((n + 3) & ~U(3)));
        std::memcpy(stream.code.data(), header, sizeof header);
        std::memcpy(stream.code.data() + sizeof header, bytes + offset, n);
        stream.position = 0;
        stream.update();
        assert(stream.position == stream.code.size());
    };
    rejects([&] { write(token - 1); });
    rejects([&] { write(token + 49); });
    rejects([&] { write(token + 8, 0); });
    stream.map(token + 4, other, 0, VK_WHOLE_SIZE, second.data());
    rejects([&] { write(token + 8); }); // ambiguous mapped address
    stream.unmap(other);
    write(token + 8);
    assert(!std::memcmp(destination.data() + 8, live, 16));
    rejects([&] { write(token); });
    rejects([&] { write(token + 16); });
    rejects([&] { write(token + 8, 8); });
    stream.writeDescriptor(token + 24, 16, bytes + 24, live);
    update(0, 64);
    std::array<U, 8> expected{0x8008, 0x1018, 0x2468, 0x1018, 0x2468, 0x8050, 0x8060, 0x8070};
    assert(!std::memcmp(destination.data(), expected.data(), sizeof expected));
    update(13, 21);
    assert(!std::memcmp(destination.data(), expected.data(), sizeof expected));
    recorded[1] ^= 1;
    rejects([&] { update(8, 1); });
    generated[0] = 0x5678;
    write(token + 8); // new query in the same slot replaces the old bytes
    update(0, 64);
    expected[1] = 0x5678;
    assert(!std::memcmp(destination.data(), expected.data(), sizeof expected));
    stream.unmap(memory);
    rejects([&] { write(token + 8); });
    stream.map(token, other, 0, VK_WHOLE_SIZE, second.data());
    update(0, 64);
    for (auto &word : recorded)
        word += 0x7000;
    assert(!std::memcmp(second.data(), recorded.data(), sizeof recorded));
}
