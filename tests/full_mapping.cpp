// Drive the actual map/submit/unmap hooks with host bytes and no Vulkan driver.
#include "../native/full_layer.hpp"
#include <cassert>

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
    auto &alloc = recorder().allocations[device];
    alloc.sizes[memory] = bytes.size();
    mapped(device, memory, 0, bytes.size(), bytes.data());
    if (mode == "optimal" || mode == "explicit" || mode == "alias" ||
        mode == "destroy" || mode == "suballocation" || mode.find("linear") == 0) {
        auto image = reinterpret_cast<VkImage>(&bytes);
        VkImageCreateInfo info{};
        info.tiling = mode.find("linear") == 0 ? VK_IMAGE_TILING_LINEAR : VK_IMAGE_TILING_OPTIMAL;
        info.usage = mode == "linear_source" ? VK_IMAGE_USAGE_TRANSFER_SRC_BIT : VK_IMAGE_USAGE_TRANSFER_DST_BIT;
        if (mode == "linear_initialized") info.initialLayout = VK_IMAGE_LAYOUT_PREINITIALIZED;
        if (mode == "linear_alias") info.flags = VK_IMAGE_CREATE_ALIAS_BIT;
        alloc.createdImage(image, info, mode == "suballocation" ? page : bytes.size());
        alloc.bind(memory, image, 0);
        const bool exclusive = info.tiling == VK_IMAGE_TILING_OPTIMAL ?
            mode != "suballocation" : mode == "linear_copy" || mode == "linear_flush";
        assert(alloc.imageOnly(memory) == exclusive);
        if (mode == "alias") alloc.bind(memory, VK_NULL_HANDLE, 0);
        if (mode == "destroy") alloc.destroyImage(image);
        // A device may still be copying the first page between submits.
        bytes[0] = 7;
        beforeSubmit(device);
        if (mode == "explicit" || mode == "linear_flush") {
            VkMappedMemoryRange range{VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, nullptr, memory, 0, page};
            ranges(device, 1, &range, false);
        }
        unmapped(device, memory, true);
        assert(alloc.bindings.empty() && !recorder().shadowBytes);
        return recorder().failed;
    }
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
