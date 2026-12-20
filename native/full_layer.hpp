// Linux x86-64 explicit layer support for the generated Vulkan entry points.
// The caller wraps MTK_FULL_LOG in the capture container after process exit.
#pragma once
#ifndef VK_NO_PROTOTYPES
#define VK_NO_PROTOTYPES
#endif
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <tuple>
#include <type_traits>
#include <unordered_map>
#include <vector>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "The capture profile requires a little-endian host"
#endif
static_assert(sizeof(void *) == 8);

// Defined alongside the generated entry points in the including translation unit.
static PFN_vkVoidFunction generated(const char *name);
static const char *const *full_instance_commands();
static const char *const *full_device_commands();


namespace full_layer {

struct Mapping {
    uint64_t offset;
    const unsigned char *address;
    std::vector<unsigned char> snapshot;
};

struct Allocations {
    std::unordered_map<VkDeviceMemory, uint64_t> sizes;
    std::map<VkDeviceMemory, Mapping> maps;
};

struct Recorder {
    std::recursive_mutex mutex;
    FILE *file = nullptr;
    FILE *data = nullptr;
    uint32_t uid = 0;
    uint32_t padding = 0;
    std::string path;
    bool failed = false;
    std::unordered_map<VkDevice, Allocations> allocations;
    struct Primary { VkDevice device; VkCommandPool pool; };
    std::unordered_map<VkCommandBuffer, Primary> primaries;
    size_t shadowBytes = 0;

    // Called with the recorder lock before the driver can recycle handles.
    void forgetPrimaries(VkDevice device, VkCommandPool pool = VK_NULL_HANDLE) {
        for (auto it = primaries.begin(); it != primaries.end();) {
            if (it->second.device == device && (!pool || it->second.pool == pool))
                it = primaries.erase(it);
            else
                ++it;
        }
    }

    void fail(const char *why) {
        if (failed) return;
        failed = true;
        std::fprintf(stderr, "MTK full: %s\n", why);
        if (data) {
            std::fclose(data);
            data = nullptr;
        }
        if (file) {
            std::fclose(file);
            file = nullptr;
            std::remove(path.c_str());
        }
    }

    // Only the container writer requests a separate data file. Other
    // consumers of MTK_FULL_LOG expect mapped writes inline.
    bool external(const void *ptr, uint32_t n) {
        if (n <= (256u << 10) || failed) return false;
        if (!data) {
            const char *name = std::getenv("MTK_FULL_DATA");
            if (!name || !*name) return false;
            data = std::fopen(name, "wbx");
            if (!data) { fail("cannot create MTK_FULL_DATA"); return false; }
        }
        // Alignment precedes the next record. Do not pad the last payload.
        const uint32_t zero = 0, header[] = {uid, n};
        if (std::fwrite(&zero, 1, padding, data) != padding ||
            std::fwrite(header, sizeof header, 1, data) != 1 ||
            std::fwrite(ptr, 1, n, data) != n || std::fflush(data))
            fail("short external data write");
        padding = (-n) & 3;
        return true;
    }

    void write(const void *ptr, size_t n) {
        if (!n || failed) return;
        if (!ptr) { fail("missing record bytes"); return; }
        if (!file) {
            const char *name = std::getenv("MTK_FULL_LOG");
            if (!name || !*name) { fail("missing MTK_FULL_LOG"); return; }
            path = name;
            file = std::fopen(path.c_str(), "wbx");
            if (!file) { fail("cannot create MTK_FULL_LOG"); return; }
        }
        if (std::fwrite(ptr, 1, n, file) != n) fail("short command stream write");
    }
};

// The host program can destroy objects in an atexit handler after C++
// destructors have run in the layer. Keep the registry alive until exit.
inline Recorder &recorder() {
    static Recorder *state = new Recorder;
    return *state;
}
} // namespace full_layer

// One lock per serialized call. Never hold it across an application command
// forwarded to a driver that may wait for another application's thread.
class Event {
    full_layer::Recorder &state = full_layer::recorder();
    std::lock_guard<std::recursive_mutex> lock{state.mutex};
public:
    Event() { ++state.uid; }
    void bytes(const void *ptr, size_t n) { state.write(ptr, n); }
    template<class T> void put(const T &value) {
        static_assert(std::is_trivially_copyable_v<T>);
        bytes(&value, sizeof value);
    }
    void fail(const char *reason) { state.fail(reason); }
    ~Event() {
        if (state.file && std::fflush(state.file)) state.fail("command stream flush failed");
    }
};

namespace full_layer {
using Lock = std::lock_guard<std::recursive_mutex>;

// Emit only changed pages. A map-relative offset is paired with the exact
// address token returned by vkMapMemory, including on offset mappings.
inline void sample(Mapping &m, uint64_t start, uint64_t count, bool invalidate = false) {
    if (invalidate) {
        std::memcpy(m.snapshot.data() + start, m.address + start, count);
        return;
    }
    constexpr uint64_t page = 4096;
    const uint64_t end = start + count;
    auto changed = [&](uint64_t pos) {
        return std::memcmp(m.address + pos, m.snapshot.data() + pos, std::min(page, end - pos)) != 0;
    };
    while (start < end && !recorder().failed) {
        if (!changed(start)) { start += std::min(page, end - start); continue; }
        uint64_t pos = start;
        do { pos += std::min(page, end - pos); } while (pos < end && changed(pos));
        const uint64_t length = pos - start;
        std::memcpy(m.snapshot.data() + start, m.address + start, length);
        Event event;
        event.put(uint32_t(0x04020003));
        event.put(reinterpret_cast<uint64_t>(m.address));
        event.put(start);
        if (recorder().external(m.snapshot.data() + start, length)) {
            event.put(UINT64_MAX);
        } else {
            event.put(length);
            event.bytes(m.snapshot.data() + start, length);
            const uint32_t zero = 0;
            event.bytes(&zero, (-length) & 3);
        }
        start = pos;
    }
}

inline void mapped(VkDevice device, VkDeviceMemory memory, uint64_t offset, uint64_t count, void *address) {
    auto &s = recorder();
    Lock lock(s.mutex);
    auto &memoryState = s.allocations[device];
    if (s.failed) return;
    auto it = memoryState.sizes.find(memory);
    if (!address || it == memoryState.sizes.end() || offset >= it->second || memoryState.maps.count(memory)) {
        s.fail("invalid mapped allocation");
        return;
    }
    if (count == VK_WHOLE_SIZE) count = it->second - offset;
    if (!count || count > it->second - offset || count > (1ull << 30) - s.shadowBytes) {
        s.fail("invalid or oversized map (1 GiB live snapshot limit)");
        return;
    }
    auto *ptr = static_cast<unsigned char *>(address);
    try {
        memoryState.maps.emplace(memory, Mapping{offset, ptr, std::vector<unsigned char>(ptr, ptr + count)});
        s.shadowBytes += count;
    } catch (const std::bad_alloc &) {
        s.fail("cannot allocate mapped-memory snapshot");
    }
}

inline void unmapped(VkDevice device, VkDeviceMemory memory, bool freeAllocation = false) {
    auto &s = recorder();
    Lock lock(s.mutex);
    auto &memoryState = s.allocations[device];
    auto it = memoryState.maps.find(memory);
    if (it != memoryState.maps.end()) {
        size_t n = it->second.snapshot.size();
        sample(it->second, 0, n);
        s.shadowBytes -= n;
        memoryState.maps.erase(it);
    }
    if (freeAllocation) memoryState.sizes.erase(memory);
}

inline void beforeSubmit(VkDevice device) {
    auto &s = recorder();
    Lock lock(s.mutex);
    auto &memoryState = s.allocations[device];
    for (auto &entry : memoryState.maps)
        sample(entry.second, 0, entry.second.snapshot.size());
}

inline void ranges(VkDevice device, uint32_t n, const VkMappedMemoryRange *ranges, bool invalidate) {
    auto &s = recorder();
    Lock lock(s.mutex);
    auto &memoryState = s.allocations[device];
    if (s.failed) return;
    for (uint32_t i = 0; i < n; ++i) {
        const auto &range = ranges[i];
        auto it = memoryState.maps.find(range.memory);
        if (it == memoryState.maps.end() || range.offset < it->second.offset) {
            s.fail("untracked mapped range");
            return;
        }
        auto &m = it->second;
        uint64_t start = range.offset - m.offset;
        if (start >= m.snapshot.size()) { s.fail("invalid mapped offset"); return; }
        uint64_t length = m.snapshot.size() - start;
        if (range.size != VK_WHOLE_SIZE) length = std::min(length, range.size);
        sample(m, start, length, invalidate);
    }
}

// The Vulkan loader stores the same dispatch-table pointer in the first
// word of a logical device, its queues and its command buffers.
inline const void *dispatchKey(const void *handle) {
    const void *key = nullptr;
    if (handle) std::memcpy(&key, handle, sizeof key);
    return key;
}

struct DeviceDispatch {
    VkDevice device;
    PFN_vkGetDeviceProcAddr get;
    std::unordered_map<std::string, PFN_vkVoidFunction> commands;
};

struct InstanceDispatch {
    VkInstance instance;
    PFN_vkGetInstanceProcAddr get;
    PFN_GetPhysicalDeviceProcAddr physical;
    VkPhysicalDevice first;
    std::unordered_map<std::string, PFN_vkVoidFunction> commands;
};

struct Dispatch {
    std::recursive_mutex mutex;
    std::unordered_map<const void *, InstanceDispatch> instances;
    std::unordered_map<const void *, DeviceDispatch> devices;
};

inline Dispatch &dispatch() {
    static Dispatch *state = new Dispatch;
    return *state;
}

template<class T> T *chain(const void *next, VkStructureType type) {
    while (next) {
        auto *link = static_cast<T *>(const_cast<void *>(next));
        if (link->sType == type && link->function == VK_LAYER_LINK_INFO) return link;
        next = link->pNext;
    }
    return nullptr;
}

inline VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *allocator,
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
    if (r != VK_SUCCESS) return r;
    InstanceDispatch table{*out, get, physical, VK_NULL_HANDLE, {}};
    for (auto names = full_instance_commands(); *names; ++names)
        table.commands[*names] = get(*out, *names);
    table.commands["vkDestroyInstance"] = get(*out, "vkDestroyInstance");
    auto enumerate = reinterpret_cast<PFN_vkEnumeratePhysicalDevices>(get(*out, "vkEnumeratePhysicalDevices"));
    uint32_t count = 1;
    if (enumerate) {
        auto status = enumerate(*out, &count, &table.first);
        if ((status != VK_SUCCESS && status != VK_INCOMPLETE) || !count) table.first = VK_NULL_HANDLE;
    }
    auto &d = dispatch();
    Lock lock(d.mutex);
    d.instances.emplace(dispatchKey(*out), std::move(table));
    return r;
}

inline VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                             const VkAllocationCallbacks *allocator, VkDevice *out) {
    auto *link = chain<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    auto get = layer->pfnNextGetDeviceProcAddr;
    auto &d = dispatch();
    VkInstance instance;
    {
        Lock lock(d.mutex);
        auto it = d.instances.find(dispatchKey(gpu));
        if (it == d.instances.end()) return VK_ERROR_INITIALIZATION_FAILED;
        instance = it->second.instance;
    }
    auto create = reinterpret_cast<PFN_vkCreateDevice>(
        layer->pfnNextGetInstanceProcAddr(instance, "vkCreateDevice"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    link->u.pLayerInfo = layer->pNext;
    VkResult r = create(gpu, info, allocator, out);
    if (r != VK_SUCCESS) return r;
    DeviceDispatch table{*out, get, {}};
    for (auto names = full_device_commands(); *names; ++names)
        table.commands[*names] = get(*out, *names);
    for (const char *name : {"vkDestroyDevice", "vkGetBufferMemoryRequirements",
                             "vkGetImageMemoryRequirements", "vkGetSwapchainImagesKHR"})
        table.commands[name] = get(*out, name);
    Lock lock(d.mutex);
    d.devices.emplace(dispatchKey(*out), std::move(table));
    return r;
}

template<class Fn, class Handle> Fn resolve(const char *name, Handle handle, VkDevice *owner = nullptr) {
    auto &d = dispatch();
    Lock lock(d.mutex);
    if constexpr (std::is_same_v<Handle, VkInstance> || std::is_same_v<Handle, VkPhysicalDevice>) {
        auto inst = d.instances.find(dispatchKey(handle));
        if (inst == d.instances.end()) return nullptr;
        auto &commands = inst->second.commands;
        auto fn = commands.find(name);
        return fn == commands.end() ? nullptr : reinterpret_cast<Fn>(fn->second);
    } else {
        auto dev = d.devices.find(dispatchKey(handle));
        if (dev == d.devices.end()) return nullptr;
        if (owner) *owner = dev->second.device;
        auto &commands = dev->second.commands;
        auto fn = commands.find(name);
        return fn == commands.end() ? nullptr : reinterpret_cast<Fn>(fn->second);
    }
}

inline void destroyDevice(VkDevice device) {
    auto &d = dispatch();
    {
        Lock lock(d.mutex);
        d.devices.erase(dispatchKey(device));
    }
    auto &s = recorder();
    Lock lock(s.mutex);
    s.forgetPrimaries(device);
    auto it = s.allocations.find(device);
    if (it == s.allocations.end()) return;
    for (auto &entry : it->second.maps)
        s.shadowBytes -= entry.second.snapshot.size();
    s.allocations.erase(it);
}

inline void destroyInstance(VkInstance instance) {
    auto &d = dispatch();
    Lock lock(d.mutex);
    d.instances.erase(dispatchKey(instance));
}
} // namespace full_layer

// Collect the first device's capabilities below the layer. Keep driver calls
// outside both dispatch and event locks. Core 1.0 queries work even when the
// application has not enabled VK_KHR_get_physical_device_properties2.
struct DeviceManifest {
    VkPhysicalDevice gpu = VK_NULL_HANDLE;
    VkPhysicalDeviceProperties properties{};
    VkPhysicalDeviceMemoryProperties memory{};
    VkPhysicalDeviceFeatures features{};
    std::vector<VkExtensionProperties> extensions;
    std::vector<VkQueueFamilyProperties> queues;

    bool query(VkInstance instance) {
        PFN_vkGetInstanceProcAddr get;
        {
            auto &d = full_layer::dispatch();
            full_layer::Lock lock(d.mutex);
            auto it = d.instances.find(full_layer::dispatchKey(instance));
            if (it == d.instances.end() || !it->second.first) return false;
            get = it->second.get;
            gpu = it->second.first;
        }
        auto enumerate = reinterpret_cast<PFN_vkEnumerateDeviceExtensionProperties>(
            get(instance, "vkEnumerateDeviceExtensionProperties"));
        auto getProps = reinterpret_cast<PFN_vkGetPhysicalDeviceProperties>(
            get(instance, "vkGetPhysicalDeviceProperties"));
        auto getMemory = reinterpret_cast<PFN_vkGetPhysicalDeviceMemoryProperties>(
            get(instance, "vkGetPhysicalDeviceMemoryProperties"));
        auto getFeatures = reinterpret_cast<PFN_vkGetPhysicalDeviceFeatures>(
            get(instance, "vkGetPhysicalDeviceFeatures"));
        auto getQueues = reinterpret_cast<PFN_vkGetPhysicalDeviceQueueFamilyProperties>(
            get(instance, "vkGetPhysicalDeviceQueueFamilyProperties"));
        if (!enumerate || !getProps || !getMemory || !getFeatures || !getQueues) return false;
        // Stay within the player's 1 MiB search window for device creation.
        uint32_t count = 0;
        if (enumerate(gpu, nullptr, &count, nullptr) != VK_SUCCESS || count > 3072) return false;
        if (count) {
            extensions.resize(count);
            if (enumerate(gpu, nullptr, &count, extensions.data()) != VK_SUCCESS) return false;
            extensions.resize(count);
        }
        getProps(gpu, &properties);
        getMemory(gpu, &memory);
        getFeatures(gpu, &features);
        getQueues(gpu, &count, nullptr);
        if (!count || count > 256) return false;
        queues.resize(count);
        getQueues(gpu, &count, queues.data());
        return count == queues.size();
    }
};

inline VkMemoryRequirements full_buffer_requirements(VkDevice device, VkBuffer buffer) {
    auto next = full_layer::resolve<PFN_vkGetBufferMemoryRequirements>("vkGetBufferMemoryRequirements", device);
    VkMemoryRequirements result{};
    if (next) next(device, buffer, &result);
    else Event().fail("missing buffer memory query");
    return result;
}

inline VkMemoryRequirements full_image_requirements(VkDevice device, VkImage image) {
    auto next = full_layer::resolve<PFN_vkGetImageMemoryRequirements>("vkGetImageMemoryRequirements", device);
    VkMemoryRequirements result{};
    if (next) next(device, image, &result);
    else Event().fail("missing image memory query");
    return result;
}

inline uint32_t full_swapchain_count(VkDevice device, VkSwapchainKHR swapchain) {
    auto next = full_layer::resolve<PFN_vkGetSwapchainImagesKHR>("vkGetSwapchainImagesKHR", device);
    uint32_t count = 0;
    if (!next || next(device, swapchain, &count, nullptr) != VK_SUCCESS || !count)
        Event().fail("missing swapchain image count");
    return count;
}

// Each generated wrapper calls this with its own PFN type and arguments,
// then serializes its parameters and return values with Event.
template<class Fn, class... Args>
std::invoke_result_t<Fn, Args...> forward_vk(const char *name, Args... args) {
    using Result = std::invoke_result_t<Fn, Args...>;
    if constexpr (std::is_same_v<Fn, PFN_vkCreateInstance>) {
        return full_layer::createInstance(args...);
    } else if constexpr (std::is_same_v<Fn, PFN_vkCreateDevice>) {
        return full_layer::createDevice(args...);
    } else {
        auto a = std::tie(args...);
        VkDevice owner = VK_NULL_HANDLE;
        Fn next = full_layer::resolve<Fn>(name, std::get<0>(a), &owner);
        if (!next) {
            Event().fail(name);
            if constexpr (std::is_same_v<Result, VkResult>) return VK_ERROR_EXTENSION_NOT_PRESENT;
            else if constexpr (!std::is_void_v<Result>) return Result{};
            else return;
        }
        if constexpr (std::is_same_v<Fn, PFN_vkFreeCommandBuffers>) {
            auto &s = full_layer::recorder();
            full_layer::Lock lock(s.mutex);
            for (uint32_t i = 0; i < std::get<2>(a); ++i)
                s.primaries.erase(std::get<3>(a)[i]);
        } else if constexpr (std::is_same_v<Fn, PFN_vkDestroyCommandPool>) {
            auto &s = full_layer::recorder();
            full_layer::Lock lock(s.mutex);
            s.forgetPrimaries(owner, std::get<1>(a));
        } else if constexpr (std::is_same_v<Fn, PFN_vkUnmapMemory>) {
            full_layer::unmapped(owner, std::get<1>(a));
        } else if constexpr (std::is_same_v<Fn, PFN_vkFreeMemory>) {
            full_layer::unmapped(owner, std::get<1>(a), true);
        } else if constexpr (std::is_same_v<Fn, PFN_vkQueueSubmit> ||
                             std::is_same_v<Fn, PFN_vkQueueSubmit2>) {
            full_layer::beforeSubmit(owner);
        } else if constexpr (std::is_same_v<Fn, PFN_vkFlushMappedMemoryRanges>) {
            if (!std::strcmp(name, "vkFlushMappedMemoryRanges"))
                full_layer::ranges(owner, std::get<1>(a), std::get<2>(a), false);
#ifdef VK_KHR_map_memory2
        } else if constexpr (std::is_same_v<Fn, PFN_vkUnmapMemory2KHR>) {
            full_layer::unmapped(owner, std::get<1>(a)->memory);
#endif
        }
        if constexpr (std::is_void_v<Result>) {
            if constexpr (std::is_same_v<Fn, PFN_vkDestroyDevice>) full_layer::destroyDevice(owner);
            if constexpr (std::is_same_v<Fn, PFN_vkDestroyInstance>) full_layer::destroyInstance(std::get<0>(a));
            next(args...);
        } else {
            Result r = next(args...);
            if constexpr (std::is_same_v<Fn, PFN_vkAllocateMemory>) {
                if (r == VK_SUCCESS) {
                    auto &s = full_layer::recorder();
                    full_layer::Lock lock(s.mutex);
                    s.allocations[owner].sizes[*std::get<3>(a)] = std::get<1>(a)->allocationSize;
                }
            } else if constexpr (std::is_same_v<Fn, PFN_vkMapMemory>) {
                if (r == VK_SUCCESS)
                    full_layer::mapped(owner, std::get<1>(a), std::get<2>(a), std::get<3>(a), *std::get<5>(a));
#ifdef VK_KHR_map_memory2
            } else if constexpr (std::is_same_v<Fn, PFN_vkMapMemory2KHR>) {
                auto info = std::get<1>(a);
                if (r == VK_SUCCESS)
                    full_layer::mapped(owner, info->memory, info->offset, info->size, *std::get<2>(a));
#endif
            } else if constexpr (std::is_same_v<Fn, PFN_vkInvalidateMappedMemoryRanges>) {
                if (r == VK_SUCCESS && !std::strcmp(name, "vkInvalidateMappedMemoryRanges"))
                    full_layer::ranges(owner, std::get<1>(a), std::get<2>(a), true);
            }
            return r;
        }
    }
}

namespace full_layer {
inline PFN_vkVoidFunction hook(const char *name, PFN_vkVoidFunction next) {
    if (!next) return nullptr;
    auto wrapper = generated(name);
    return wrapper ? wrapper : next;
}

inline PFN_vkVoidFunction deviceProc(VkDevice dev, const char *name) {
    if (!std::strcmp(name, "vkGetDeviceProcAddr"))
        return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    auto &d = dispatch();
    PFN_vkGetDeviceProcAddr get;
    {
        Lock lock(d.mutex);
        auto it = d.devices.find(dispatchKey(dev));
        if (it == d.devices.end()) return nullptr;
        get = it->second.get;
    }
    auto next = get(dev, name);
    return hook(name, next);
}

inline PFN_vkVoidFunction instanceProc(VkInstance instance, const char *name) {
    if (!std::strcmp(name, "vkGetInstanceProcAddr"))
        return reinterpret_cast<PFN_vkVoidFunction>(instanceProc);
    if (!std::strcmp(name, "vkGetDeviceProcAddr"))
        return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    if (!std::strcmp(name, "vkCreateInstance")) return generated(name);
    auto &d = dispatch();
    PFN_vkGetInstanceProcAddr get;
    {
        Lock lock(d.mutex);
        auto it = d.instances.find(dispatchKey(instance));
        if (it == d.instances.end()) return nullptr;
        get = it->second.get;
    }
    if (!std::strcmp(name, "vkCreateDevice")) return generated(name);
    return hook(name, get(instance, name));
}

inline PFN_vkVoidFunction physicalProc(VkInstance instance, const char *name) {
    auto &d = dispatch();
    PFN_GetPhysicalDeviceProcAddr get;
    {
        Lock lock(d.mutex);
        auto it = d.instances.find(dispatchKey(instance));
        if (it == d.instances.end()) return nullptr;
        get = it->second.physical;
    }
    return get ? hook(name, get(instance, name)) : nullptr;
}
} // namespace full_layer

extern "C" VKAPI_ATTR VkResult VKAPI_CALL
vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *info) {
    if (!info || info->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    info->loaderLayerInterfaceVersion = 2;
    info->pfnGetInstanceProcAddr = full_layer::instanceProc;
    info->pfnGetDeviceProcAddr = full_layer::deviceProc;
    info->pfnGetPhysicalDeviceProcAddr = full_layer::physicalProc;
    return VK_SUCCESS;
}
