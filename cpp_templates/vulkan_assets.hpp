// Included by the generated frame. Handles in the capture are keys only.
#pragma once
uint64_t lookupHandle(const Stream& s, uint64_t token) {
    return s.lookup(token);
}

// Push constants can contain captured buffer device addresses.
void patchAddresses(Stream& s, void* data, size_t size) {
    s.addresses.patch(data, size);
}

// Each call owns its own range in parameters.bin. Editing a draw or a
// viewport does not move any subsequent command's arguments.
Stream& parameters(Stream& s, size_t offset) {
    s.require(offset >= 20 && offset <= s.code.size(), "missing frame parameters");
    s.temporaries.clear();
    s.allocated = 0;
    s.start = s.position = offset;
    return s;
}

void shader(Stream& s, VkDevice device, uint64_t token, VkShaderModuleCreateFlags flags,
                   const char* path) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    const auto size = std::streamoff(file.tellg());
    s.require(file && size >= 20 && size % 4 == 0 && size <= (64 << 20), "bad shader file");
    std::vector<uint32_t> words(size / 4);
    file.seekg(0);
    s.require(file.read(reinterpret_cast<char*>(words.data()), size) && words[0] == 0x07230203,
              "invalid SPIR-V");
    VkShaderModuleCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO;
    info.flags = flags;
    info.codeSize = size;
    info.pCode = words.data();
    VkShaderModule module{};
    s.require(vkCreateShaderModule(device, &info, nullptr, &module) == VK_SUCCESS,
              "vkCreateShaderModule failed");
    s.bind({token}, &module);
}

// Each launch uses a fresh copy of the four captured shader table regions.
// Relocate their buffer device addresses only after the device has been created.
void traceRays(Stream& s, VkCommandBuffer command, VkStridedDeviceAddressRegionKHR (&tables)[4],
               uint32_t width, uint32_t height, uint32_t depth) {
    for (auto& table : tables)
        table.deviceAddress = s.addresses.translate(table.deviceAddress);
    auto launch = s.proc<PFN_vkCmdTraceRaysKHR>("vkCmdTraceRaysKHR", command);
    launch(command, &tables[0], &tables[1], &tables[2], &tables[3], width, height, depth);
}
