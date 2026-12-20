// Linux Vulkan explicit layer. Only the loader negotiation entry point is exported
// as a Vulkan function. All other entry points go through the dispatch chain.
// The private MTKCARBON_LOG file is consumed by the Python encoder after the target
// exits. Emit a batch only when its submission succeeded. Unsupported markers
// let the encoder reject mixed workloads rather than replay just the staging
// copies in an application that draws or dispatches an unknown pipeline.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <locale>
#include <memory>
#include <sstream>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace {
using std::to_string;
using Lock = std::lock_guard<std::mutex>;

struct Instance {
    VkInstance handle;
    PFN_vkGetInstanceProcAddr get;
    PFN_GetPhysicalDeviceProcAddr getPhysical;
};

struct Buffer {
    uint64_t id;
    VkDeviceSize size;
    bool transfer;
    bool declared = false;
    VkDeviceMemory memory = VK_NULL_HANDLE;
    VkDeviceSize binding = 0;
    std::vector<unsigned char> initial{};
};

struct Mapping {
    const unsigned char *data;
    VkDeviceSize offset;
    VkDeviceSize size;
    bool covers(VkDeviceSize start, VkDeviceSize length) const {
        return start >= offset && length <= size && start - offset <= size - length;
    }
};
using Ref = std::shared_ptr<Buffer>;

struct Command {
    Ref first, second;
    std::string text;
    bool wholeWrite = false;
};
using Commands = std::vector<Command>;

struct Recording {
    VkCommandPool pool;
    std::shared_ptr<Commands> commands;
    VkPipeline pipeline = VK_NULL_HANDLE;
    VkDescriptorSet set = VK_NULL_HANDLE;
};

struct Swapchain {
    VkExtent2D extent;
    std::vector<VkImage> images;
};

struct Compute {
    uint32_t shaders = 0, pipelines = 0, writes = 0, x = 0;
    VkShaderModule module = VK_NULL_HANDLE;
    VkPipeline pipeline = VK_NULL_HANDLE;
    VkDescriptorSet set = VK_NULL_HANDLE;
    std::weak_ptr<Buffer> storage;
    std::string code;
};

#if defined(VK_VERSION_1_4)
#define MAP_HOOKS(F) F(MapMemory2) F(MapMemory2KHR) F(UnmapMemory2) F(UnmapMemory2KHR)
#elif defined(VK_KHR_map_memory2)
#define MAP_HOOKS(F) F(MapMemory2KHR) F(UnmapMemory2KHR)
#else
#define MAP_HOOKS(F)
#endif

#define DEVICE_HOOKS(F) \
    F(DestroyDevice) F(CreateBuffer) F(DestroyBuffer) \
    F(BindBufferMemory) F(BindBufferMemory2) F(BindBufferMemory2KHR) \
    F(MapMemory) F(UnmapMemory) F(FreeMemory) F(FlushMappedMemoryRanges) MAP_HOOKS(F) \
    F(AllocateCommandBuffers) F(FreeCommandBuffers) F(DestroyCommandPool) \
    F(BeginCommandBuffer) F(CmdExecuteCommands) \
    F(CmdFillBuffer) F(CmdUpdateBuffer) F(CmdCopyBuffer) F(CmdCopyBuffer2) F(CmdCopyBuffer2KHR) \
    F(CreateSwapchainKHR) F(GetSwapchainImagesKHR) F(DestroySwapchainKHR) F(CmdClearColorImage) \
    F(CreateShaderModule) F(CreateComputePipelines) F(UpdateDescriptorSets) F(CmdBindPipeline) \
    F(CmdBindDescriptorSets) F(CmdDispatch) F(CmdDispatchIndirect) \
    F(CmdDraw) F(CmdDrawIndexed) F(CmdDrawIndirect) F(CmdDrawIndexedIndirect) \
    F(QueueSubmit) F(QueueSubmit2) F(QueueSubmit2KHR)

struct Device {
    PFN_vkGetDeviceProcAddr get;
#define ENTRY(name) PFN_vk##name name;
    DEVICE_HOOKS(ENTRY)
#undef ENTRY
    std::unordered_map<VkBuffer, Ref> buffers;
    std::unordered_map<VkSwapchainKHR, Swapchain> swapchains;
    Compute compute;
    std::unordered_map<VkDeviceMemory, Mapping> mappings;
    std::unordered_map<VkCommandBuffer, Recording> recordings;
};

// Vulkan dispatchable objects share the first pointer with their parent instance
// or device. Non-dispatchable buffer handles are scoped to the device.
void *key(const void *object) {
    void *table;
    std::memcpy(&table, object, sizeof table);
    return table;
}

std::mutex mutex;
// Keep the registry until the last vkDestroyInstance. Application atexit
// handlers can destroy Vulkan objects after a layer's static destructors run.
struct Registry {
    std::unordered_map<void *, Instance> instances;
    std::unordered_map<void *, std::shared_ptr<Device>> devices;
};
Registry *registry = nullptr;
uint64_t nextId = 1;

// Do not hold the state mutex while calling another layer or the driver.
std::shared_ptr<Device> device(const void *object) {
    Lock lock(mutex);
    return registry->devices.at(key(object));
}

Instance instance(const void *object) {
    Lock lock(mutex);
    return registry->instances.at(key(object));
}

template<class Link>
Link *chain(const void *next, VkStructureType type) {
    while (next) {
        auto *link = static_cast<Link *>(const_cast<void *>(next));
        if (link->sType == type && link->function == VK_LAYER_LINK_INFO)
            return link;
        next = link->pNext;
    }
    return nullptr;
}

VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *allocator,
                        VkInstance *out) {
    auto *link = chain<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    auto get = layer->pfnNextGetInstanceProcAddr;
    auto physical = layer->pfnNextGetPhysicalDeviceProcAddr;
    link->u.pLayerInfo = layer->pNext;
    auto create = reinterpret_cast<PFN_vkCreateInstance>(get(nullptr, "vkCreateInstance"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    VkResult r = create(info, allocator, out);
    if (r == VK_SUCCESS) {
        Lock lock(mutex);
        if (!registry) registry = new Registry;
        registry->instances[key(*out)] = {*out, get, physical};
    }
    return r;
}

void destroyInstance(VkInstance handle, const VkAllocationCallbacks *allocator) {
    auto get = instance(handle).get;
    auto destroy = reinterpret_cast<PFN_vkDestroyInstance>(get(handle, "vkDestroyInstance"));
    {
        Lock lock(mutex);
        registry->instances.erase(key(handle));
        if (registry->instances.empty()) {
            delete registry;
            registry = nullptr;
        }
    }
    destroy(handle, allocator);
}

VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                      const VkAllocationCallbacks *allocator, VkDevice *out) {
    auto *link = chain<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    auto get = layer->pfnNextGetDeviceProcAddr;
    auto create = reinterpret_cast<PFN_vkCreateDevice>(
        layer->pfnNextGetInstanceProcAddr(instance(gpu).handle, "vkCreateDevice"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    link->u.pLayerInfo = layer->pNext;
    VkResult r = create(gpu, info, allocator, out);
    if (r == VK_SUCCESS) {
        auto d = std::make_shared<Device>();
        d->get = get;
#define RESOLVE(name) d->name = reinterpret_cast<PFN_vk##name>(get(*out, "vk" #name));
        DEVICE_HOOKS(RESOLVE)
#undef RESOLVE
        Lock lock(mutex);
        registry->devices[key(*out)] = d;
    }
    return r;
}

void DestroyDevice(VkDevice handle, const VkAllocationCallbacks *allocator) {
    auto d = device(handle);
    {
        Lock lock(mutex);
        registry->devices.erase(key(handle));
    }
    d->DestroyDevice(handle, allocator);
}

VkResult CreateBuffer(VkDevice handle, const VkBufferCreateInfo *info,
                      const VkAllocationCallbacks *allocator, VkBuffer *out) {
    auto d = device(handle);
    VkResult r = d->CreateBuffer(handle, info, allocator, out);
    if (r == VK_SUCCESS) {
        Lock lock(mutex);
        d->buffers[*out] = std::make_shared<Buffer>(Buffer{
            nextId++, info->size,
            bool(info->usage & (VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT))});
    }
    return r;
}

void DestroyBuffer(VkDevice handle, VkBuffer buffer, const VkAllocationCallbacks *allocator) {
    auto d = device(handle);
    {
        Lock lock(mutex);
        d->buffers.erase(buffer);
    }
    d->DestroyBuffer(handle, buffer, allocator);
}

// A mapping may start before the bind, or at a nonzero allocation offset.
// Read only bound bytes explicitly covered by an application flush, never
// allocation padding, post-submit output or the contents of arbitrary maps.
void bindBuffer(Device &d, VkBuffer buffer, VkDeviceMemory memory, VkDeviceSize offset) {
    Lock lock(mutex);
    auto &buf = *d.buffers.at(buffer);
    buf.memory = memory;
    buf.binding = offset;
}

VkResult BindBufferMemory(VkDevice handle, VkBuffer buffer, VkDeviceMemory memory, VkDeviceSize offset) {
    auto d = device(handle);
    VkResult r = d->BindBufferMemory(handle, buffer, memory, offset);
    if (r == VK_SUCCESS) bindBuffer(*d, buffer, memory, offset);
    return r;
}

template<class Bind>
VkResult bindBuffers(Device &d, Bind next, VkDevice handle, uint32_t n, const VkBindBufferMemoryInfo *infos) {
    VkResult r = next(handle, n, infos);
    if (r == VK_SUCCESS) {
        for (uint32_t i = 0; i < n; ++i)
            bindBuffer(d, infos[i].buffer, infos[i].memory, infos[i].memoryOffset);
    }
    return r;
}

VkResult BindBufferMemory2(VkDevice handle, uint32_t n, const VkBindBufferMemoryInfo *infos) {
    auto d = device(handle);
    return bindBuffers(*d, d->BindBufferMemory2, handle, n, infos);
}

VkResult BindBufferMemory2KHR(VkDevice handle, uint32_t n, const VkBindBufferMemoryInfo *infos) {
    auto d = device(handle);
    return bindBuffers(*d, d->BindBufferMemory2KHR, handle, n, infos);
}

void mapped(Device &d, VkDeviceMemory memory, VkDeviceSize offset, VkDeviceSize size, void *data) {
    Lock lock(mutex);
    d.mappings[memory] = {static_cast<const unsigned char *>(data), offset, size};
}

void unmapped(Device &d, VkDeviceMemory memory) {
    Lock lock(mutex);
    d.mappings.erase(memory);
}

VkResult MapMemory(VkDevice handle, VkDeviceMemory memory, VkDeviceSize offset, VkDeviceSize size,
                   VkMemoryMapFlags flags, void **data) {
    auto d = device(handle);
    VkResult r = d->MapMemory(handle, memory, offset, size, flags, data);
    if (r == VK_SUCCESS) mapped(*d, memory, offset, size, *data);
    return r;
}

void UnmapMemory(VkDevice handle, VkDeviceMemory memory) {
    auto d = device(handle);
    unmapped(*d, memory);
    d->UnmapMemory(handle, memory);
}

void FreeMemory(VkDevice handle, VkDeviceMemory memory, const VkAllocationCallbacks *allocator) {
    auto d = device(handle);
    unmapped(*d, memory); // vkFreeMemory implicitly unmaps.
    d->FreeMemory(handle, memory, allocator);
}

#ifdef VK_KHR_map_memory2
VkResult MapMemory2KHR(VkDevice handle, const VkMemoryMapInfoKHR *info, void **data) {
    auto d = device(handle);
    VkResult r = d->MapMemory2KHR(handle, info, data);
    if (r == VK_SUCCESS) mapped(*d, info->memory, info->offset, info->size, *data);
    return r;
}

VkResult UnmapMemory2KHR(VkDevice handle, const VkMemoryUnmapInfoKHR *info) {
    auto d = device(handle);
    VkResult r = d->UnmapMemory2KHR(handle, info);
    if (r == VK_SUCCESS) unmapped(*d, info->memory);
    return r;
}
#endif

#ifdef VK_VERSION_1_4
VkResult MapMemory2(VkDevice handle, const VkMemoryMapInfo *info, void **data) {
    auto d = device(handle);
    VkResult r = d->MapMemory2(handle, info, data);
    if (r == VK_SUCCESS) mapped(*d, info->memory, info->offset, info->size, *data);
    return r;
}

VkResult UnmapMemory2(VkDevice handle, const VkMemoryUnmapInfo *info) {
    auto d = device(handle);
    VkResult r = d->UnmapMemory2(handle, info);
    if (r == VK_SUCCESS) unmapped(*d, info->memory);
    return r;
}
#endif

VkResult FlushMappedMemoryRanges(VkDevice handle, uint32_t n, const VkMappedMemoryRange *ranges) {
    auto d = device(handle);
    VkResult r = d->FlushMappedMemoryRanges(handle, n, ranges);
    if (r != VK_SUCCESS) return r;
    Lock lock(mutex);
    for (uint32_t i = 0; i < n; ++i) {
        const auto &range = ranges[i];
        auto m = d->mappings.find(range.memory);
        if (m == d->mappings.end()) continue;
        const Mapping &map = m->second;
        Mapping flushed{nullptr, range.offset, range.size};
        for (const auto &entry : d->buffers) {
            auto &buf = *entry.second;
            if (!buf.transfer || buf.declared || buf.memory != range.memory ||
                buf.binding != range.offset || buf.size > (64u << 20) ||
                !map.covers(buf.binding, buf.size) ||
                !flushed.covers(buf.binding, buf.size)) continue;
            const auto *start = map.data + (buf.binding - map.offset);
            buf.initial.assign(start, start + buf.size);
        }
    }
    return r;
}

VkResult AllocateCommandBuffers(VkDevice handle, const VkCommandBufferAllocateInfo *info,
                                VkCommandBuffer *out) {
    auto d = device(handle);
    VkResult r = d->AllocateCommandBuffers(handle, info, out);
    if (r == VK_SUCCESS) {
        Lock lock(mutex);
        for (uint32_t i = 0; i < info->commandBufferCount; ++i)
            d->recordings[out[i]] = {info->commandPool, nullptr};
    }
    return r;
}

void FreeCommandBuffers(VkDevice handle, VkCommandPool pool, uint32_t n, const VkCommandBuffer *buffers) {
    auto d = device(handle);
    {
        Lock lock(mutex);
        for (uint32_t i = 0; i < n; ++i) d->recordings.erase(buffers[i]);
    }
    d->FreeCommandBuffers(handle, pool, n, buffers);
}

void DestroyCommandPool(VkDevice handle, VkCommandPool pool, const VkAllocationCallbacks *allocator) {
    auto d = device(handle);
    {
        Lock lock(mutex);
        for (auto i = d->recordings.begin(); i != d->recordings.end();) {
            if (i->second.pool == pool) i = d->recordings.erase(i);
            else ++i;
        }
    }
    d->DestroyCommandPool(handle, pool, allocator);
}

// Every valid recording, including one after a pool reset, starts with Begin.
// Keep older submissions alive while their vkQueueSubmit is in progress.
VkResult BeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *info) {
    auto d = device(cb);
    VkResult r = d->BeginCommandBuffer(cb, info);
    if (r == VK_SUCCESS) {
        Lock lock(mutex);
        auto &rec = d->recordings.at(cb);
        rec = {rec.pool, std::make_shared<Commands>()};
    }
    return r;
}

void CmdExecuteCommands(VkCommandBuffer cb, uint32_t n, const VkCommandBuffer *secondary) {
    auto d = device(cb);
    d->CmdExecuteCommands(cb, n, secondary);
    Lock lock(mutex);
    auto &primary = *d->recordings.at(cb).commands;
    for (uint32_t i = 0; i < n; ++i) {
        const auto &commands = *d->recordings.at(secondary[i]).commands;
        primary.insert(primary.end(), commands.begin(), commands.end());
    }
}

void CmdFillBuffer(VkCommandBuffer cb, VkBuffer dst, VkDeviceSize offset, VkDeviceSize size,
                   uint32_t value) {
    auto d = device(cb);
    d->CmdFillBuffer(cb, dst, offset, size, value);
    Lock lock(mutex);
    Ref buf = d->buffers.at(dst);
    if (size == VK_WHOLE_SIZE) size = (buf->size - offset) & ~VkDeviceSize(3);
    if (size) d->recordings.at(cb).commands->push_back({buf, {},
        "fill " + to_string(buf->id) + " " + to_string(offset) + " " + to_string(size) +
        " " + to_string(value), offset == 0 && size == buf->size});
}

std::string hexadecimal(const void *data, VkDeviceSize size) {
    const auto *bytes = static_cast<const unsigned char *>(data);
    const char digits[] = "0123456789abcdef";
    std::string hex;
    hex.reserve(size * 2);
    for (VkDeviceSize i = 0; i < size; ++i) {
        hex += digits[bytes[i] >> 4];
        hex += digits[bytes[i] & 15];
    }
    return hex;
}

std::string update(const Buffer &buf, VkDeviceSize offset, VkDeviceSize size, const void *data) {
    return "update " + to_string(buf.id) + " " + to_string(offset) + " " + to_string(size) + " " +
           hexadecimal(data, size);
}

void CmdUpdateBuffer(VkCommandBuffer cb, VkBuffer dst, VkDeviceSize offset, VkDeviceSize size,
                     const void *data) {
    auto d = device(cb);
    d->CmdUpdateBuffer(cb, dst, offset, size, data);
    // The caller's data is only valid during vkCmdUpdateBuffer.
    Lock lock(mutex);
    Ref buf = d->buffers.at(dst);
    d->recordings.at(cb).commands->push_back({buf, {}, update(*buf, offset, size, data),
                                             offset == 0 && size == buf->size});
}

template<class Region>
void copy(Device &d, VkCommandBuffer cb, VkBuffer src, VkBuffer dst, uint32_t n, const Region *regions) {
    Lock lock(mutex);
    Ref from = d.buffers.at(src), to = d.buffers.at(dst);
    auto &commands = *d.recordings.at(cb).commands;
    for (uint32_t i = 0; i < n; ++i) {
        const auto &r = regions[i];
        commands.push_back({from, to, "copy " + to_string(from->id) + " " + to_string(to->id) +
            " " + to_string(r.srcOffset) + " " + to_string(r.dstOffset) + " " + to_string(r.size),
            r.dstOffset == 0 && r.size == to->size});
    }
}

void CmdCopyBuffer(VkCommandBuffer cb, VkBuffer src, VkBuffer dst, uint32_t n, const VkBufferCopy *regions) {
    auto d = device(cb);
    d->CmdCopyBuffer(cb, src, dst, n, regions);
    copy(*d, cb, src, dst, n, regions);
}

void CmdCopyBuffer2(VkCommandBuffer cb, const VkCopyBufferInfo2 *info) {
    auto d = device(cb);
    d->CmdCopyBuffer2(cb, info);
    copy(*d, cb, info->srcBuffer, info->dstBuffer, info->regionCount, info->pRegions);
}

void CmdCopyBuffer2KHR(VkCommandBuffer cb, const VkCopyBufferInfo2 *info) {
    auto d = device(cb);
    d->CmdCopyBuffer2KHR(cb, info);
    copy(*d, cb, info->srcBuffer, info->dstBuffer, info->regionCount, info->pRegions);
}

// Limit clear replay to a single color plane in an RGBA8 swapchain. A clear
// on an unrelated image must never be reported as a displayed frame.
VkResult CreateSwapchainKHR(VkDevice handle, const VkSwapchainCreateInfoKHR *info,
                            const VkAllocationCallbacks *allocator, VkSwapchainKHR *out) {
    auto d = device(handle);
    VkResult r = d->CreateSwapchainKHR(handle, info, allocator, out);
    if (r == VK_SUCCESS && info->imageArrayLayers == 1 &&
        info->imageFormat == VK_FORMAT_R8G8B8A8_UNORM) {
        Lock lock(mutex);
        d->swapchains[*out] = {info->imageExtent, {}};
    }
    return r;
}

VkResult GetSwapchainImagesKHR(VkDevice handle, VkSwapchainKHR chain, uint32_t *n, VkImage *images) {
    auto d = device(handle);
    VkResult r = d->GetSwapchainImagesKHR(handle, chain, n, images);
    if (images && (r == VK_SUCCESS || r == VK_INCOMPLETE)) {
        Lock lock(mutex);
        auto it = d->swapchains.find(chain);
        if (it != d->swapchains.end() && *n >= it->second.images.size())
            it->second.images.assign(images, images + *n);
    }
    return r;
}

void DestroySwapchainKHR(VkDevice handle, VkSwapchainKHR chain, const VkAllocationCallbacks *allocator) {
    auto d = device(handle);
    {
        Lock lock(mutex);
        d->swapchains.erase(chain);
    }
    d->DestroySwapchainKHR(handle, chain, allocator);
}

void CmdClearColorImage(VkCommandBuffer cb, VkImage image, VkImageLayout layout,
                        const VkClearColorValue *color, uint32_t n,
                        const VkImageSubresourceRange *ranges) {
    auto d = device(cb);
    d->CmdClearColorImage(cb, image, layout, color, n, ranges);
    Lock lock(mutex);
    auto &commands = *d->recordings.at(cb).commands;
    for (const auto &pair : d->swapchains) {
        const auto &chain = pair.second;
        if (std::find(chain.images.begin(), chain.images.end(), image) == chain.images.end()) continue;
        std::ostringstream text;
        text.imbue(std::locale::classic());
        text.precision(std::numeric_limits<float>::max_digits10);
        text << "clear " << chain.extent.width << ' ' << chain.extent.height;
        for (float c : color->float32) text << ' ' << c;
        commands.push_back({{}, {}, text.str()});
        return;
    }
    commands.push_back({{}, {}, "unsupported clear"});
}

// Only model the computeheadless profile: one shader, one compute pipeline,
// specialization constant 0 equal to X, one whole storage buffer at set 0,
// binding 0. Do not guess which shader/descriptor belongs to a dispatch.
VkResult CreateShaderModule(VkDevice handle, const VkShaderModuleCreateInfo *info,
                            const VkAllocationCallbacks *allocator, VkShaderModule *out) {
    auto d = device(handle);
    VkResult r = d->CreateShaderModule(handle, info, allocator, out);
    if (r == VK_SUCCESS) {
        Lock lock(mutex);
        auto &c = d->compute;
        if (++c.shaders == 1 && info->codeSize >= 20 && info->codeSize <= (1u << 20) &&
            info->pCode[0] == 0x07230203) {
            c.module = *out;
            c.code = hexadecimal(info->pCode, info->codeSize);
        }
    }
    return r;
}

VkResult CreateComputePipelines(VkDevice handle, VkPipelineCache cache, uint32_t n,
                                const VkComputePipelineCreateInfo *infos,
                                const VkAllocationCallbacks *allocator, VkPipeline *out) {
    auto d = device(handle);
    VkResult r = d->CreateComputePipelines(handle, cache, n, infos, allocator, out);
    Lock lock(mutex);
    auto &c = d->compute;
    if (++c.pipelines != 1 || r != VK_SUCCESS || n != 1) return r;
    const auto &stage = infos->stage;
    const auto *spec = stage.pSpecializationInfo;
    if (stage.module && stage.module == c.module && !std::strcmp(stage.pName, "main") &&
        spec && spec->mapEntryCount == 1 && spec->pMapEntries->constantID == 0 &&
        spec->pMapEntries->offset == 0 && spec->pMapEntries->size == 4 && spec->dataSize == 4) {
        std::memcpy(&c.x, spec->pData, 4);
        c.pipeline = *out;
    }
    return r;
}

void UpdateDescriptorSets(VkDevice handle, uint32_t n, const VkWriteDescriptorSet *writes,
                          uint32_t copies, const VkCopyDescriptorSet *copyInfos) {
    auto d = device(handle);
    d->UpdateDescriptorSets(handle, n, writes, copies, copyInfos);
    Lock lock(mutex);
    auto &c = d->compute;
    if (++c.writes != 1 || copies || n != 1 || writes->dstBinding || writes->dstArrayElement ||
        writes->descriptorType != VK_DESCRIPTOR_TYPE_STORAGE_BUFFER || writes->descriptorCount != 1)
        return;
    const auto &info = *writes->pBufferInfo;
    auto it = d->buffers.find(info.buffer);
    if (it != d->buffers.end() && !info.offset &&
        (info.range == VK_WHOLE_SIZE || info.range == it->second->size)) {
        c.set = writes->dstSet;
        c.storage = it->second;
    }
}

void CmdBindPipeline(VkCommandBuffer cb, VkPipelineBindPoint point, VkPipeline pipeline) {
    auto d = device(cb);
    d->CmdBindPipeline(cb, point, pipeline);
    if (point == VK_PIPELINE_BIND_POINT_COMPUTE) {
        Lock lock(mutex);
        d->recordings.at(cb).pipeline = pipeline;
    }
}

void CmdBindDescriptorSets(VkCommandBuffer cb, VkPipelineBindPoint point, VkPipelineLayout layout,
                           uint32_t first, uint32_t n, const VkDescriptorSet *sets,
                           uint32_t dynamicCount, const uint32_t *offsets) {
    auto d = device(cb);
    d->CmdBindDescriptorSets(cb, point, layout, first, n, sets, dynamicCount, offsets);
    if (point == VK_PIPELINE_BIND_POINT_COMPUTE) {
        Lock lock(mutex);
        d->recordings.at(cb).set = !first && n == 1 && !dynamicCount ? sets[0] : VK_NULL_HANDLE;
    }
}

void CmdDispatch(VkCommandBuffer cb, uint32_t x, uint32_t y, uint32_t z) {
    auto d = device(cb);
    d->CmdDispatch(cb, x, y, z);
    Lock lock(mutex);
    const auto &c = d->compute;
    auto &rec = d->recordings.at(cb);
    auto buf = c.storage.lock();
    if (c.shaders == 1 && c.pipelines == 1 && c.writes == 1 &&
        c.pipeline && rec.pipeline == c.pipeline && c.set && rec.set == c.set &&
        buf && buf->size == VkDeviceSize(x) * 4 && c.x == x && y == 1 && z == 1) {
        rec.commands->push_back({buf, {}, "shader " + c.code});
        rec.commands->push_back({{}, {}, "dispatch " + to_string(x) + " 1 1"});
    } else {
        rec.commands->push_back({{}, {}, "unsupported dispatch"});
    }
}

void unsupported(Device &d, VkCommandBuffer cb, const char *reason) {
    Lock lock(mutex);
    auto &commands = *d.recordings.at(cb).commands;
    if (commands.empty() || commands.back().text != reason)
        commands.push_back({{}, {}, reason});
}

void CmdDraw(VkCommandBuffer cb, uint32_t n, uint32_t instances, uint32_t vertex, uint32_t first) {
    auto d = device(cb);
    d->CmdDraw(cb, n, instances, vertex, first);
    unsupported(*d, cb, "unsupported draw");
}

void CmdDrawIndexed(VkCommandBuffer cb, uint32_t n, uint32_t instances, uint32_t index,
                    int32_t vertex, uint32_t first) {
    auto d = device(cb);
    d->CmdDrawIndexed(cb, n, instances, index, vertex, first);
    unsupported(*d, cb, "unsupported draw");
}

void CmdDrawIndirect(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize off, uint32_t n, uint32_t stride) {
    auto d = device(cb);
    d->CmdDrawIndirect(cb, buffer, off, n, stride);
    unsupported(*d, cb, "unsupported draw");
}

void CmdDrawIndexedIndirect(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize off, uint32_t n, uint32_t stride) {
    auto d = device(cb);
    d->CmdDrawIndexedIndirect(cb, buffer, off, n, stride);
    unsupported(*d, cb, "unsupported draw");
}

void CmdDispatchIndirect(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize off) {
    auto d = device(cb);
    d->CmdDispatchIndirect(cb, buffer, off);
    unsupported(*d, cb, "unsupported dispatch");
}

// Snapshot the list in submission order. One command buffer may be submitted
// multiple times. Only successful submissions become visible in the log.
using Batch = std::vector<std::shared_ptr<const Commands>>;

void collect(Batch &batch, Device &d, const VkSubmitInfo &info) {
    for (uint32_t i = 0; i < info.commandBufferCount; ++i)
        batch.push_back(d.recordings.at(info.pCommandBuffers[i]).commands);
}

void collect(Batch &batch, Device &d, const VkSubmitInfo2 &info) {
    for (uint32_t i = 0; i < info.commandBufferInfoCount; ++i)
        batch.push_back(d.recordings.at(info.pCommandBufferInfos[i].commandBuffer).commands);
}

void emit(const Batch &batch) {
    const char *path = std::getenv("MTKCARBON_LOG");
    if (!path || !*path) return;
    Lock lock(mutex);
    static bool started = false;
    std::string output;
    for (const auto &commands : batch) {
        for (const Command &cmd : *commands) {
            for (const auto &buf : {cmd.first, cmd.second}) {
                if (!buf || buf->declared) continue;
                output += "buffer " + to_string(buf->id) + " " + to_string(buf->size) + "\n";
                // The first command may overwrite the entire buffer. For
                // copies only the destination can discard its initial bytes.
                if (!cmd.wholeWrite || (cmd.second && buf == cmd.first)) {
                    for (size_t off = 0; off < buf->initial.size(); off += 65536) {
                        size_t length = std::min<size_t>(65536, buf->initial.size() - off);
                        auto line = update(*buf, off, length, buf->initial.data() + off);
                        if (buf->size % 4) line.replace(0, 6, "host");
                        output += line + "\n";
                    }
                }
                std::vector<unsigned char>().swap(buf->initial);
                buf->declared = true;
            }
            output += cmd.text + "\n";
        }
    }
    if (output.empty()) return;
    output += "submit\n";
    FILE *file = std::fopen(path, started ? "ab" : "wb");
    bool ok = file && std::fwrite(output.data(), 1, output.size(), file) == output.size();
    if (file && std::fclose(file)) ok = false;
    if (!ok) std::fprintf(stderr, "MTKCarbon: failed to write %s\n", path);
    started = true;
}

template<class Info, class Submit>
VkResult submit(Device &d, Submit next, VkQueue queue, uint32_t n, const Info *infos, VkFence fence) {
    Batch batch;
    {
        Lock lock(mutex);
        for (uint32_t i = 0; i < n; ++i) collect(batch, d, infos[i]);
    }
    VkResult r = next(queue, n, infos, fence);
    if (r == VK_SUCCESS) emit(batch);
    return r;
}

VkResult QueueSubmit(VkQueue q, uint32_t n, const VkSubmitInfo *infos, VkFence fence) {
    auto d = device(q);
    return submit(*d, d->QueueSubmit, q, n, infos, fence);
}

VkResult QueueSubmit2(VkQueue q, uint32_t n, const VkSubmitInfo2 *infos, VkFence fence) {
    auto d = device(q);
    return submit(*d, d->QueueSubmit2, q, n, infos, fence);
}

VkResult QueueSubmit2KHR(VkQueue q, uint32_t n, const VkSubmitInfo2 *infos, VkFence fence) {
    auto d = device(q);
    return submit(*d, d->QueueSubmit2KHR, q, n, infos, fence);
}

PFN_vkVoidFunction intercepted(const char *name, PFN_vkVoidFunction next) {
    if (!next) return nullptr; // Do not expose unavailable extensions.
#define MATCH(fn) if (!std::strcmp(name, "vk" #fn)) return reinterpret_cast<PFN_vkVoidFunction>(fn);
    DEVICE_HOOKS(MATCH)
#undef MATCH
    return next;
}

PFN_vkVoidFunction deviceProc(VkDevice handle, const char *name) {
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    if (!handle) return nullptr;
    return intercepted(name, device(handle)->get(handle, name));
}

PFN_vkVoidFunction instanceProc(VkInstance handle, const char *name) {
    if (!std::strcmp(name, "vkGetInstanceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(instanceProc);
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    if (!std::strcmp(name, "vkCreateInstance")) return reinterpret_cast<PFN_vkVoidFunction>(createInstance);
    if (!handle) return nullptr;
    if (!std::strcmp(name, "vkDestroyInstance")) return reinterpret_cast<PFN_vkVoidFunction>(destroyInstance);
    if (!std::strcmp(name, "vkCreateDevice")) return reinterpret_cast<PFN_vkVoidFunction>(createDevice);
    return intercepted(name, instance(handle).get(handle, name));
}

PFN_vkVoidFunction physicalProc(VkInstance handle, const char *name) {
    auto get = instance(handle).getPhysical;
    return get ? get(handle, name) : nullptr;
}
} // namespace

extern "C" VKAPI_ATTR VkResult VKAPI_CALL
vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *info) {
    if (!info || info->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    info->loaderLayerInterfaceVersion = 2;
    info->pfnGetInstanceProcAddr = instanceProc;
    info->pfnGetDeviceProcAddr = deviceProc;
    info->pfnGetPhysicalDeviceProcAddr = physicalProc;
    return VK_SUCCESS;
}
