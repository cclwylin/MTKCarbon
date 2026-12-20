// Drive the actual map/submit/unmap hooks with host bytes and no Vulkan driver.
#include "../native/full_layer.hpp"

// The sample never dispatches a Vulkan command.
static PFN_vkVoidFunction generated(const char *) { return nullptr; }
static const char *const *full_instance_commands() { return nullptr; }
static const char *const *full_device_commands() { return nullptr; }

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const std::string mode(argv[1]);
    constexpr size_t page = 4096;
    std::vector<unsigned char> bytes((mode == "large" ? 68 : 4) * page + 3, 0);
    if (mode == "nonzero") bytes[2 * page] = 5;

    using namespace full_layer;
    VkDevice device{};
    VkDeviceMemory memory{};
    recorder().allocations[device].sizes[memory] = bytes.size();
    mapped(device, memory, 0, bytes.size(), bytes.data());
    if (mode == "submit") beforeSubmit(device);
    if (mode == "flush" || mode == "invalidate") {
        VkMappedMemoryRange range{VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, nullptr, memory, 0, 64};
        ranges(device, 1, &range, mode == "invalidate");
    }
    // Skip the leading page, change the next page and a three-byte tail.
    bytes[page] = 2;
    bytes[bytes.size() - 3] = 4;
    unmapped(device, memory, mode == "free");
    return recorder().failed || recorder().shadowBytes != 0;
}
