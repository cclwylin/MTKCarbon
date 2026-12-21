// Run after make. The stub ICD returns only the documented fields and leaves
// sentinels in all trailing slots. None of those slots should be recorded.
#include "../native/full.cpp"
#include <cassert>

static VkResult status = VK_SUCCESS;
static uint32_t returned = 1;
static VkResult VKAPI_CALL extensions(VkPhysicalDevice, const char *, uint32_t *count,
                                      VkExtensionProperties *items) {
    *count = returned;
    if (items && status == VK_SUCCESS && returned == 1) {
        std::strcpy(items->extensionName, "VK_TEST");
        items->specVersion = 19;
    }
    return status;
}

static VkResult VKAPI_CALL memoryFd(VkDevice, const VkMemoryGetFdInfoKHR *, int *fd) {
    if (status == VK_SUCCESS) *fd = 14;
    return status;
}

static void VKAPI_CALL memory(VkPhysicalDevice, VkPhysicalDeviceMemoryProperties *out) {
    out->memoryTypeCount = out->memoryHeapCount = 1;
    out->memoryTypes[0] = {VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0};
    out->memoryHeaps[0] = {4096, VK_MEMORY_HEAP_DEVICE_LOCAL_BIT};
}

static void VKAPI_CALL subresource(VkDevice, VkImage, const VkImageSubresource *,
                                   VkSubresourceLayout *out) {
    out->offset = 8;
    out->size = 768;
    out->rowPitch = 128;
}

static bool resolved = false;
static VkResult VKAPI_CALL createPass2(VkDevice, const VkRenderPassCreateInfo2 *info,
                                       const VkAllocationCallbacks *, VkRenderPass *out) {
    assert(info->attachmentCount == 1 && info->subpassCount == 1);
    *out = reinterpret_cast<VkRenderPass>(0x1234);
    return VK_SUCCESS;
}

// Carbon 0.17 uses different core/KHR opcodes and the same nested layout.
static void stencilLayouts(VkDevice device, const void *table, FILE *file) {
    VkAttachmentDescriptionStencilLayout stencil{};
    stencil.sType = VK_STRUCTURE_TYPE_ATTACHMENT_DESCRIPTION_STENCIL_LAYOUT;
    stencil.stencilInitialLayout = VK_IMAGE_LAYOUT_STENCIL_ATTACHMENT_OPTIMAL;
    stencil.stencilFinalLayout = VK_IMAGE_LAYOUT_STENCIL_READ_ONLY_OPTIMAL;
    VkAttachmentDescription2 attachment{};
    attachment.sType = VK_STRUCTURE_TYPE_ATTACHMENT_DESCRIPTION_2;
    attachment.pNext = &stencil;
    attachment.format = VK_FORMAT_D24_UNORM_S8_UINT;
    attachment.samples = VK_SAMPLE_COUNT_1_BIT;
    attachment.initialLayout = attachment.finalLayout = VK_IMAGE_LAYOUT_DEPTH_ATTACHMENT_OPTIMAL;
    VkAttachmentReferenceStencilLayout layout{};
    layout.sType = VK_STRUCTURE_TYPE_ATTACHMENT_REFERENCE_STENCIL_LAYOUT;
    layout.stencilLayout = VK_IMAGE_LAYOUT_STENCIL_ATTACHMENT_OPTIMAL;
    VkAttachmentReference2 ref{};
    ref.sType = VK_STRUCTURE_TYPE_ATTACHMENT_REFERENCE_2;
    ref.pNext = &layout;
    ref.layout = attachment.initialLayout;
    VkSubpassDescription2 sub{};
    sub.sType = VK_STRUCTURE_TYPE_SUBPASS_DESCRIPTION_2;
    sub.pDepthStencilAttachment = &ref;
    VkRenderPassCreateInfo2 info{};
    info.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO_2;
    info.attachmentCount = info.subpassCount = 1;
    info.pAttachments = &attachment;
    info.pSubpasses = &sub;
    for (bool khr : {false, true}) {
        const char *name = khr ? "vkCreateRenderPass2KHR" : "vkCreateRenderPass2";
        full_layer::dispatch().devices[table].commands[name] =
            reinterpret_cast<PFN_vkVoidFunction>(createPass2);
        auto create = reinterpret_cast<PFN_vkCreateRenderPass2>(generated(name));
        VkRenderPass pass{};
        auto start = std::ftell(file);
        assert(create && create(device, &info, nullptr, &pass) == VK_SUCCESS);
        uint32_t words[78];
        assert(std::ftell(file) == start + 312);
        assert(std::fseek(file, start, SEEK_SET) == 0);
        assert(std::fread(words, 1, sizeof words, file) == sizeof words);
        assert(words[0] == (khr ? 0x04000134u : 0x04000175u));
        assert(words[5] == info.sType && words[14] == attachment.sType);
        assert(words[17] == stencil.sType && words[20] == stencil.stencilInitialLayout);
        assert(words[21] == stencil.stencilFinalLayout && words[36] == sub.sType);
        assert(words[52] == ref.sType && words[55] == layout.sType);
        assert(words[58] == layout.stencilLayout && words[60] == ref.layout);
        assert(words[75] == VK_SUCCESS && words[76] == 0x1234 && words[77] == 0);
        assert(std::fseek(file, 0, SEEK_END) == 0);
    }
}

static void VKAPI_CALL resolveImage(VkCommandBuffer, VkImage, VkImageLayout,
                                    VkImage, VkImageLayout, uint32_t count,
                                    const VkImageResolve *regions) {
    assert(count == 2 && regions[1].srcOffset.x == 128);
    resolved = true;
}

static void VKAPI_CALL getDescriptor(VkDevice, const VkDescriptorGetInfoEXT *info,
                                      size_t size, void *out) {
    std::memset(out, int(info->type), size);
}

static unsigned pushed = 0;
static void VKAPI_CALL pushDescriptor(VkCommandBuffer, VkPipelineBindPoint point,
                                      VkPipelineLayout, uint32_t set, uint32_t count,
                                      const VkWriteDescriptorSet *writes) {
    assert(point == VK_PIPELINE_BIND_POINT_COMPUTE && set == 0 && count == 1);
    assert(writes[0].descriptorCount == 2 && writes[0].pImageInfo[1].imageView);
    ++pushed;
}

// Vulkan 1.4's core entry point is a separate Carbon command from the KHR alias.
static void pushDescriptors(VkCommandBuffer cmd, const void *table, FILE *file) {
    auto layout = reinterpret_cast<VkPipelineLayout>(0x1234);
    VkDescriptorImageInfo images[2]{};
    for (unsigned i = 0; i < 2; ++i) {
        images[i].imageView = reinterpret_cast<VkImageView>(uintptr_t(0x100 + i));
        images[i].imageLayout = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
    }
    VkWriteDescriptorSet write{};
    write.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
    write.descriptorType = VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE;
    write.descriptorCount = 2;
    write.pImageInfo = images;
    for (bool khr : {false, true}) {
        const char *name = khr ? "vkCmdPushDescriptorSetKHR" : "vkCmdPushDescriptorSet";
        full_layer::dispatch().devices[table].commands[name] =
            reinterpret_cast<PFN_vkVoidFunction>(pushDescriptor);
        auto push = reinterpret_cast<PFN_vkCmdPushDescriptorSet>(generated(name));
        assert(push);
        auto start = std::ftell(file);
        push(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &write);
        uint32_t words[39];
        assert(std::ftell(file) == start + long(sizeof words));
        assert(std::fseek(file, start, SEEK_SET) == 0);
        assert(std::fread(words, 1, sizeof words, file) == sizeof words);
        assert(words[0] == (khr ? 0x040000cfu : 0x040002afu));
        assert(words[3] == VK_PIPELINE_BIND_POINT_COMPUTE && words[4] == 0x1234 && words[6] == 0);
        assert(words[7] == 1 && words[10] == 1 && words[12] == write.sType);
        assert(words[19] == 2 && words[20] == write.descriptorType && words[23] == 2);
        assert(words[27] == 0x100 && words[29] == images[0].imageLayout);
        assert(words[32] == 0x101 && words[34] == images[1].imageLayout);
        assert(std::fseek(file, 0, SEEK_END) == 0);
    }
    assert(pushed == 2);
}

static void VKAPI_CALL pushTemplate2(VkCommandBuffer, const VkPushDescriptorSetWithTemplateInfo *info) {
    assert(info && !info->pNext && info->set == 1 && info->pData);
    ++pushed;
}

// Carbon 0.17's WithTemplate2 recording repeats the data token, which its
// own player misreads. An unchained call can use the equivalent legacy form.
static void pushTemplateWire(VkCommandBuffer cmd, const void *table, FILE *file) {
    auto layout = reinterpret_cast<VkPipelineLayout>(0x2345);
    auto handle = reinterpret_cast<VkDescriptorUpdateTemplate>(0x1234);
    const VkDescriptorUpdateTemplateEntry entries[] = {
        {0, 0, 1, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 0, 24},
        {1, 0, 2, VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER, 80, 8},
        {2, 0, 1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 120, 24}};
    VkDescriptorUpdateTemplateCreateInfo ci{
        VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO, nullptr, 0, 3, entries,
        VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS, VK_NULL_HANDLE,
        VK_PIPELINE_BIND_POINT_COMPUTE, layout, 1};
    assert(PushTemplates::supported(&ci));
    pushTemplates.remember(handle, &ci);
    uint64_t data[18];
    std::memset(data, 0xab, sizeof data); // unused sampler, alignment and inter-entry gaps
    data[1] = 0x101;
    data[2] = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
    data[10] = 0x202;
    data[11] = 0x303;
    data[15] = 0x404;
    data[16] = 16;
    data[17] = 64;
    const VkPushDescriptorSetWithTemplateInfo info{
        VK_STRUCTURE_TYPE_PUSH_DESCRIPTOR_SET_WITH_TEMPLATE_INFO, nullptr, handle, layout, 1, data};
    full_layer::dispatch().devices[table].commands["vkCmdPushDescriptorSetWithTemplate2"] =
        reinterpret_cast<PFN_vkVoidFunction>(pushTemplate2);
    auto push = reinterpret_cast<PFN_vkCmdPushDescriptorSetWithTemplate2>(
        generated("vkCmdPushDescriptorSetWithTemplate2"));
    auto start = std::ftell(file);
    auto before = pushed;
    assert(push);
    push(cmd, &info);
    assert(pushed == before + 1);
    pushTemplates.layouts.erase(handle);

    // 40 bytes of arguments, 32 bytes of type/count header, 60 bytes of values.
    uint32_t packet[33];
    assert(std::ftell(file) == start + long(sizeof packet));
    assert(std::fseek(file, start, SEEK_SET) == 0);
    assert(std::fread(packet, 1, sizeof packet, file) == sizeof packet);
    assert(packet[0] == 0x040002b1 && packet[3] == 0x1234 && packet[5] == 0x2345);
    assert(packet[7] == 1 && (packet[8] || packet[9]));
    const uint32_t payload[] = {
        6, 0, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 1, VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER, 2,
        VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, 0, 0, 0x101, 0, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL,
        0x202, 0, 0x303, 0, 0x404, 0, 16, 0, 64, 0};
    assert(std::memcmp(packet + 10, payload, sizeof payload) == 0);
    assert(std::fseek(file, 0, SEEK_END) == 0);
}

static void VKAPI_CALL layoutSupport(VkDevice, const VkDescriptorSetLayoutCreateInfo *info,
                                    VkDescriptorSetLayoutSupport *support) {
    assert(info->bindingCount == 2 && info->pBindings[1].descriptorType == VK_DESCRIPTOR_TYPE_MUTABLE_EXT);
    support->supported = VK_TRUE;
}

// Carbon 0.17 includes the empty list for the fixed binding, then the
// count, pointer token, wire length and type values for the mutable binding.
static void mutableDescriptors(VkDevice device, const void *table, FILE *file) {
    auto query = reinterpret_cast<PFN_vkGetDescriptorSetLayoutSupport>(
        generated("vkGetDescriptorSetLayoutSupport"));
    assert(query);
    full_layer::dispatch().devices[table].commands["vkGetDescriptorSetLayoutSupport"] =
        reinterpret_cast<PFN_vkVoidFunction>(layoutSupport);
    const VkDescriptorType types[] = {VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER};
    const VkMutableDescriptorTypeListEXT lists[] = {{0, nullptr}, {2, types}};
    const VkMutableDescriptorTypeCreateInfoEXT mutableInfo{
        VK_STRUCTURE_TYPE_MUTABLE_DESCRIPTOR_TYPE_CREATE_INFO_EXT, nullptr, 2, lists};
    const VkDescriptorSetLayoutBinding bindings[] = {
        {0, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, 1, VK_SHADER_STAGE_COMPUTE_BIT, nullptr},
        {1, VK_DESCRIPTOR_TYPE_MUTABLE_EXT, 3, VK_SHADER_STAGE_COMPUTE_BIT, nullptr}};
    const VkDescriptorSetLayoutCreateInfo info{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        &mutableInfo, VK_DESCRIPTOR_SET_LAYOUT_CREATE_DESCRIPTOR_BUFFER_BIT_EXT, 2, bindings};
    VkDescriptorSetVariableDescriptorCountLayoutSupport variable{
        VK_STRUCTURE_TYPE_DESCRIPTOR_SET_VARIABLE_DESCRIPTOR_COUNT_LAYOUT_SUPPORT, nullptr, 0};
    VkDescriptorSetLayoutSupport out{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_SUPPORT, &variable, VK_FALSE};
    auto start = std::ftell(file);
    query(device, &info, &out);
    assert(out.supported && std::ftell(file) == start); // Forward unsupported output chains only.
    out.pNext = nullptr;
    out.supported = VK_FALSE;
    query(device, &info, &out);
    uint32_t words[50];
    assert(out.supported && std::ftell(file) == start + long(sizeof words));
    assert(std::fseek(file, start, SEEK_SET) == 0);
    assert(std::fread(words, 1, sizeof words, file) == sizeof words);
    assert(words[0] == 0x04000110 && words[5] == info.sType && words[8] == mutableInfo.sType);
    assert(words[11] == 2 && words[14] == 2 && !words[15]);
    assert(!words[16] && !words[17] && !words[18]);
    assert(words[19] == 2 && (words[20] || words[21]) && words[22] == 2 && !words[23]);
    assert(words[24] == types[0] && words[25] == types[1] && words[26] == info.flags);
    assert(words[27] == 2 && words[30] == 2 && words[39] == VK_DESCRIPTOR_TYPE_MUTABLE_EXT);
    assert(words[40] == 3 && words[46] == out.sType && !words[47] && !words[48] && words[49] == VK_TRUE);
    assert(std::fseek(file, 0, SEEK_END) == 0);
}

// Descriptor payloads are written into the application's existing map. Check
// the selected union member and map token independently of the replay codec.
static void descriptorWrites(VkDevice device, const void *table, FILE *file) {
    VkPhysicalDeviceMutableDescriptorTypeFeaturesEXT mutableFeatures{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MUTABLE_DESCRIPTOR_TYPE_FEATURES_EXT, nullptr, VK_TRUE};
    VkPhysicalDeviceMaintenance6Features maintenance6{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_6_FEATURES, &mutableFeatures, VK_TRUE};
    VkPhysicalDeviceMaintenance4Features maintenance4{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_4_FEATURES, &maintenance6, VK_TRUE};
    assert(query_chain(&maintenance4));
    auto get = reinterpret_cast<PFN_vkGetDescriptorEXT>(generated("vkGetDescriptorEXT"));
    assert(get && generated("vkGetDescriptorSetLayoutSizeEXT") &&
           generated("vkGetDescriptorSetLayoutBindingOffsetEXT") &&
           generated("vkCmdBindDescriptorBuffersEXT") &&
           generated("vkCmdBindDescriptorBufferEmbeddedSamplersEXT") &&
           generated("vkCmdSetDescriptorBufferOffsetsEXT") &&
           generated("vkCmdBindDescriptorBufferEmbeddedSamplers2EXT") &&
           generated("vkCmdSetDescriptorBufferOffsets2EXT"));
    full_layer::dispatch().devices[table].commands["vkGetDescriptorEXT"] =
        reinterpret_cast<PFN_vkVoidFunction>(getDescriptor);
    unsigned char map[64]{};
    auto memory = reinterpret_cast<VkDeviceMemory>(0x4321);
    full_layer::recorder().allocations[device].sizes[memory] = sizeof map;
    full_layer::mapped(device, memory, 0, sizeof map, map);
    VkDescriptorImageInfo image{reinterpret_cast<VkSampler>(0xdead),
                                reinterpret_cast<VkImageView>(0x1234),
                                VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
    VkDescriptorAddressInfoEXT address{VK_STRUCTURE_TYPE_DESCRIPTOR_ADDRESS_INFO_EXT,
                                       nullptr, 0x100000012ull, 16, VK_FORMAT_UNDEFINED};
    for (bool storage : {false, true}) {
        VkDescriptorGetInfoEXT info{};
        info.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_GET_INFO_EXT;
        info.type = storage ? VK_DESCRIPTOR_TYPE_STORAGE_BUFFER : VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE;
        if (storage) info.data.pStorageBuffer = &address;
        else info.data.pSampledImage = &image;
        auto dest = map + (storage ? 32 : 16);
        auto start = std::ftell(file);
        get(device, &info, 16, dest);
        const size_t tail = storage ? 19 : 16;
        uint32_t words[29];
        assert(std::ftell(file) == start + long(4 * (tail + 10)));
        assert(std::fseek(file, start, SEEK_SET) == 0);
        assert(std::fread(words, 4, tail + 10, file) == tail + 10);
        assert(words[0] == 0x0400021b && words[5] == info.sType && words[8] == info.type);
        assert(words[9] || words[10]);
        if (storage) {
            assert(words[11] == address.sType && words[14] == 0x12 && words[15] == 1);
            assert(words[16] == 16 && words[18] == VK_FORMAT_UNDEFINED);
        } else {
            assert(!words[11] && !words[12]); // Ignore sampler in a sampled image.
            assert(words[13] == 0x1234 && words[15] == image.imageLayout);
        }
        assert(words[tail] == 16 && words[tail + 4] == 16);
        assert(!std::memcmp(words + tail + 2, &dest, sizeof dest));
        assert(!std::memcmp(words + tail + 6, dest, 16));
        assert(std::fseek(file, 0, SEEK_END) == 0);
    }
    full_layer::unmapped(device, memory, true);
}

int main() {
    VkPhysicalDeviceLimits limits{};
    limits.minUniformBufferOffsetAlignment = 16;
    limits.minTexelBufferOffsetAlignment = 256;
    limits.minStorageBufferOffsetAlignment = 512;
    unsetenv("MTK_FULL_ALIGN_BUFFERS");
    align_buffers(limits);
    assert(limits.minUniformBufferOffsetAlignment == 16);
    setenv("MTK_FULL_ALIGN_BUFFERS", "1", 1);
    align_buffers(limits);
    assert(limits.minUniformBufferOffsetAlignment == 256);
    assert(limits.minTexelBufferOffsetAlignment == 256);
    assert(limits.minStorageBufferOffsetAlignment == 512);
    unsetenv("MTK_FULL_ALIGN_BUFFERS");

    auto &s = full_layer::recorder();
    s.file = std::tmpfile();
    assert(s.file);
    const void *table = &s;
    auto gpu = reinterpret_cast<VkPhysicalDevice>(&table);
    auto &commands = full_layer::dispatch().instances[table].commands;
    commands["vkEnumerateDeviceExtensionProperties"] =
        reinterpret_cast<PFN_vkVoidFunction>(extensions);
    commands["vkGetPhysicalDeviceMemoryProperties"] =
        reinterpret_cast<PFN_vkVoidFunction>(memory);

    VkExtensionProperties item;
    std::memset(&item, 0xab, sizeof item);
    auto enumerate = [&](const char *layer) {
        uint32_t count = 1;
        assert(hook_vkEnumerateDeviceExtensionProperties(gpu, layer, &count, &item) == status);
        assert(count == returned);
    };
    status = VK_ERROR_LAYER_NOT_PRESENT;
    enumerate(nullptr);
    status = VK_INCOMPLETE;
    enumerate(nullptr);
    status = VK_SUCCESS;
    returned = 2;
    enumerate(nullptr); // More elements reported than fit.
    returned = 1;
    enumerate("layer"); // Layer-specific queries are not supported in replay.
    assert(std::ftell(s.file) == 0);
    enumerate(nullptr);
    assert(std::ftell(s.file) == 320);
    VkPhysicalDeviceMemoryProperties props;
    std::memset(&props, 0xab, sizeof props);
    hook_vkGetPhysicalDeviceMemoryProperties(gpu, &props);
    assert(std::ftell(s.file) == 320 + 492);
    std::rewind(s.file);
    unsigned char wire[320 + 492];
    assert(std::fread(wire, 1, sizeof wire, s.file) == sizeof wire);
    assert(!std::memcmp(wire + 60, "VK_TEST", 8));
    for (size_t i = 68; i < 316; ++i) assert(!wire[i]);
    for (size_t i = 320 + 20; i < sizeof wire; ++i) assert(wire[i] != 0xab);
    assert(item.extensionName[8] == char(0xab));

    auto device = reinterpret_cast<VkDevice>(&table);
    full_layer::dispatch().devices[table].commands["vkGetImageSubresourceLayout"] =
        reinterpret_cast<PFN_vkVoidFunction>(subresource);
    VkImageSubresource plane{VK_IMAGE_ASPECT_COLOR_BIT, 0, 0};
    VkSubresourceLayout layout;
    std::memset(&layout, 0xab, sizeof layout);
    hook_vkGetImageSubresourceLayout(device, VK_NULL_HANDLE, &plane, &layout);
    assert(layout.rowPitch == 128 && !layout.arrayPitch && !layout.depthPitch);

    auto start = std::ftell(s.file);
    std::vector<VkSparseImageMemoryRequirements> sparse(2);
    sparse[1].imageMipTailFirstLod = 7;
    {
        Event e;
        requirements(e, 1, device, VkImage{}, {}, sparse);
    }
    assert(std::ftell(s.file) == start + 72 + 60 * 2);
    full_layer::dispatch().devices[table].commands["vkGetMemoryFdKHR"] =
        reinterpret_cast<PFN_vkVoidFunction>(memoryFd);
    VkMemoryGetFdInfoKHR getFd{};
    getFd.sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR;
    getFd.handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT;
    int fd = -1;
    start = std::ftell(s.file);
    status = VK_ERROR_OUT_OF_HOST_MEMORY;
    assert(hook_vkGetMemoryFdKHR(device, &getFd, &fd) == status);
    assert(fd == -1 && std::ftell(s.file) == start);
    status = VK_SUCCESS;
    assert(hook_vkGetMemoryFdKHR(device, &getFd, &fd) == status);
    assert(fd == 14 && std::ftell(s.file) == start + 60);

    // Exclusive sharing ignores the caller's queue family indices.
    uint32_t families[] = {0, 1};
    VkBufferCreateInfo buffer{};
    buffer.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO;
    buffer.pQueueFamilyIndices = families;
    buffer.queueFamilyIndexCount = 2;
    start = std::ftell(s.file);
    for (auto mode : {VK_SHARING_MODE_EXCLUSIVE, VK_SHARING_MODE_CONCURRENT}) {
        Event e;
        buffer.sharingMode = mode;
        pack(e, buffer);
        start += mode == VK_SHARING_MODE_EXCLUSIVE ? 52 : 60;
        assert(std::ftell(s.file) == start);
    }
    // A correct readback alone can miss an omitted resolve. Inspect the two
    // regions in the actual core command, independently of vkCmdResolveImage2.
    full_layer::dispatch().devices[table].commands["vkCmdResolveImage"] =
        reinterpret_cast<PFN_vkVoidFunction>(resolveImage);
    VkImageResolve regions[2]{};
    for (auto &region : regions) {
        region.srcSubresource = region.dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        region.extent = {128, 128, 1};
    }
    regions[0].srcOffset.y = regions[0].dstOffset.y = 128;
    regions[1].srcOffset.x = regions[1].dstOffset.x = 128;
    start = std::ftell(s.file);
    auto resolve = reinterpret_cast<PFN_vkCmdResolveImage>(generated("vkCmdResolveImage"));
    assert(resolve);
    resolve(reinterpret_cast<VkCommandBuffer>(&table), VK_NULL_HANDLE,
            VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_NULL_HANDLE,
            VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 2, regions);
    assert(resolved && std::ftell(s.file) == start + 56 + 2 * 68);
    assert(std::fseek(s.file, start, SEEK_SET) == 0);
    uint32_t packet[14 + 2 * 17];
    assert(std::fread(packet, 1, sizeof packet, s.file) == sizeof packet);
    assert(packet[0] == 0x0400007a && packet[9] == 2);
    assert(packet[12] == 2 && packet[13] == 0);
    static_assert(sizeof(VkImageResolve) == 68);
    assert(std::memcmp(packet + 14, regions, sizeof regions) == 0);
    stencilLayouts(device, table, s.file);
    descriptorWrites(device, table, s.file);
    mutableDescriptors(device, table, s.file);
    pushDescriptors(reinterpret_cast<VkCommandBuffer>(&table), table, s.file);
    pushTemplateWire(reinterpret_cast<VkCommandBuffer>(&table), table, s.file);
    std::fclose(s.file);
    s.file = nullptr;

    VkAccelerationStructureGeometryKHR geometry[3]{};
    VkAccelerationStructureBuildGeometryInfoKHR input{};
    input.geometryCount = 3;
    input.pGeometries = geometry;
    input.scratchData.deviceAddress = 123;
    geometry[0].geometry.triangles.vertexData.deviceAddress = 42;
    SizeQuery capture;
    assert(capture.init(input));
    assert(capture.info.scratchData.deviceAddress == 0);
    assert(capture.info.pGeometries[0].geometry.triangles.vertexData.deviceAddress == 0);
    assert(geometry[0].geometry.triangles.vertexData.deviceAddress == 42);
    geometry[2].geometryType = VK_GEOMETRY_TYPE_AABBS_KHR;
    assert(!capture.init(input)); // Mixed layout is unsupported.
    input.geometryCount = 0;
    assert(!capture.init(input));
}
