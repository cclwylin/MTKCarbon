// SNL v31vk, one frame, one device, one queue, coherent memory. The trusted
// benchmark supplies the commands. Input rows are relative to successful
// vkMapMemory calls and are sampled immediately before the specified submit.
// The final GPU outputs are captured for inspection only, never replayed.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {
struct Row {
    uint64_t map, offset, size, submit;
    uint64_t fileOffset;
};
struct Mapping {
    unsigned char *base;
    VkDeviceSize size;
};
struct Allocation {
    VkDeviceSize size;
    bool coherent;
    size_t index = SIZE_MAX;
};

struct Session {
    VkPhysicalDeviceMemoryProperties properties{};
    std::unordered_map<VkDeviceMemory, Allocation> allocations;
    std::vector<Mapping> mappings;
    std::vector<Row> plan;
    FILE *data = nullptr;
    std::string marker;
    uint64_t submit = 0;
    size_t completed = 0;
    bool replay = false;
    bool failed = false;

    ~Session() {
        if (data) std::fclose(data);
    }

    bool fail(const char *message) {
        if (!failed)
            std::fprintf(stderr, "SNL layer at submit %llu: %s\n",
                         static_cast<unsigned long long>(submit), message);
        failed = true;
        return false;
    }

    bool initialize() {
        const char *mode = std::getenv("SNL_MODE"), *planPath = std::getenv("SNL_PLAN");
        const char *raw = std::getenv("SNL_DATA"), *done = std::getenv("SNL_DONE");
        if (!mode || !planPath || !raw || !done) return fail("missing SNL_MODE, PLAN, DATA or DONE");
        replay = !std::strcmp(mode, "replay");
        if (!replay && std::strcmp(mode, "record")) return fail("invalid mode");
        marker = done;
        if (std::ifstream(marker)) return fail("completion marker already exists");
        std::ifstream input(planPath);
        std::string line;
        uint64_t total = 0;
        while (std::getline(input, line)) {
            std::istringstream fields(line);
            std::string extra;
            Row r{};
            if (!(fields >> r.map >> r.offset >> r.size >> r.submit) || fields >> extra ||
                r.map >= 78 || r.submit > 33 || !r.size || r.size > (1ull << 30) - total ||
                plan.size() >= 65536 || ((r.map == 77) != (r.submit == 33)))
                return fail("invalid map_index offset size submit_index row");
            r.fileOffset = total;
            total += r.size;
            plan.push_back(r);
        }
        if (!input.eof() || plan.empty()) return fail("missing or empty plan");
        data = std::fopen(raw, replay ? "rb" : "wb");
        if (!data) return fail("cannot open raw data");
        if (replay && (std::fseek(data, 0, SEEK_END) || std::ftell(data) != static_cast<long>(total)))
            return fail("raw data size differs from plan");
        return true;
    }

    void unmap(VkDeviceMemory memory) {
        auto it = allocations.find(memory);
        if (it != allocations.end() && it->second.index < mappings.size()) {
            mappings[it->second.index] = {};
            it->second.index = SIZE_MAX;
        }
    }

    // The shader parameters and the two dynamic allocations have known
    // extents in this scene. Validate the complete stage before modifying
    // any of its inputs. In particular a shot transition can reuse map
    // ordinals for a different mesh layout.
    bool matches(const Row &r) const {
        if (r.map >= mappings.size()) return false;
        const auto &m = mappings[r.map];
        if (!m.base || r.offset > m.size || r.size > m.size - r.offset) return false;
        if (r.map == 0) return m.size == (16u << 20);       // dynamic uniforms
        if (r.map == 45) return m.size == 13558464;        // animated mesh
        if (r.map == 77) return m.size == 160 * 90 * 4;    // final RGBA8
        return true;
    }

    void transfer() {
        if (failed || !data) return;
        for (const Row &r : plan) {
            if (r.submit == submit && !matches(r)) {
                std::fprintf(stderr, "SNL map %llu, offset %llu, size %llu\n",
                             static_cast<unsigned long long>(r.map),
                             static_cast<unsigned long long>(r.offset),
                             static_cast<unsigned long long>(r.size));
                fail("inactive, noncoherent or mismatched mapping");
                return;
            }
        }
        for (const Row &r : plan) {
            if (r.submit != submit) continue;
            // In this source profile, submit 31 renders. Stage 32 includes
            // compute output and 33 is the image after the readback copy.
            if (!replay || submit < 32) {
                if (std::fseek(data, static_cast<long>(r.fileOffset), SEEK_SET)) {
                    fail("raw data seek failed");
                    return;
                }
                auto *ptr = mappings[r.map].base + r.offset;
                size_t n = replay ? std::fread(ptr, 1, r.size, data)
                                  : std::fwrite(ptr, 1, r.size, data);
                if (n != r.size) { fail("short raw data transfer"); return; }
            }
            ++completed;
        }
    }

    void finish() {
        if (failed || !data || completed != plan.size()) return;
        int status = std::fclose(data);
        data = nullptr;
        if (status) { fail("cannot close raw data"); return; }
        FILE *done = std::fopen(marker.c_str(), "wx");
        if (!done) { fail("cannot create marker"); return; }
        bool ok = std::fputs("ok\n", done) >= 0;
        if (std::fclose(done) || !ok) fail("cannot write marker");
    }
};

Session *session;
VkInstance instance;
PFN_vkGetInstanceProcAddr getInstance;
PFN_vkGetDeviceProcAddr getDevice;
PFN_GetPhysicalDeviceProcAddr getPhysical;

#define HOOKS(F) F(DestroyDevice) F(AllocateMemory) F(FreeMemory) F(MapMemory) F(UnmapMemory) \
                 F(QueueSubmit) F(QueueWaitIdle)
#define DECLARE(name) PFN_vk##name next##name;
HOOKS(DECLARE)
#undef DECLARE

template<class T> T *chain(const void *next, VkStructureType type) {
    while (next) {
        auto *link = static_cast<T *>(const_cast<void *>(next));
        if (link->sType == type && link->function == VK_LAYER_LINK_INFO) return link;
        next = link->pNext;
    }
    return nullptr;
}

VkResult createInstance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *allocator,
                        VkInstance *out) {
    auto *link = chain<VkLayerInstanceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo || instance) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    getInstance = layer->pfnNextGetInstanceProcAddr;
    getPhysical = layer->pfnNextGetPhysicalDeviceProcAddr;
    link->u.pLayerInfo = layer->pNext;
    auto create = reinterpret_cast<PFN_vkCreateInstance>(getInstance(nullptr, "vkCreateInstance"));
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    VkResult r = create(info, allocator, out);
    if (r == VK_SUCCESS) instance = *out;
    return r;
}

void destroyInstance(VkInstance handle, const VkAllocationCallbacks *allocator) {
    auto destroy = reinterpret_cast<PFN_vkDestroyInstance>(getInstance(handle, "vkDestroyInstance"));
    destroy(handle, allocator);
    instance = VK_NULL_HANDLE;
}

VkResult createDevice(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                      const VkAllocationCallbacks *allocator, VkDevice *out) {
    auto *link = chain<VkLayerDeviceCreateInfo>(info->pNext, VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO);
    if (!link || !link->u.pLayerInfo || session) return VK_ERROR_INITIALIZATION_FAILED;
    auto *layer = link->u.pLayerInfo;
    getDevice = layer->pfnNextGetDeviceProcAddr;
    auto create = reinterpret_cast<PFN_vkCreateDevice>(
        layer->pfnNextGetInstanceProcAddr(instance, "vkCreateDevice"));
    auto properties = reinterpret_cast<PFN_vkGetPhysicalDeviceMemoryProperties>(
        getInstance(instance, "vkGetPhysicalDeviceMemoryProperties"));
    if (!create || !properties) return VK_ERROR_INITIALIZATION_FAILED;
    auto *s = new Session;
    if (!s->initialize()) { delete s; return VK_ERROR_INITIALIZATION_FAILED; }
    properties(gpu, &s->properties);
    link->u.pLayerInfo = layer->pNext;
    VkResult r = create(gpu, info, allocator, out);
    if (r != VK_SUCCESS) { delete s; return r; }
    session = s;
#define LOAD(name) next##name = reinterpret_cast<PFN_vk##name>(getDevice(*out, "vk" #name));
    HOOKS(LOAD)
#undef LOAD
    return r;
}

void DestroyDevice(VkDevice dev, const VkAllocationCallbacks *allocator) {
    if (session->completed != session->plan.size()) session->fail("incomplete plan");
    delete session;
    session = nullptr;
    nextDestroyDevice(dev, allocator);
}

VkResult AllocateMemory(VkDevice dev, const VkMemoryAllocateInfo *info,
                        const VkAllocationCallbacks *allocator, VkDeviceMemory *out) {
    auto r = nextAllocateMemory(dev, info, allocator, out);
    if (r == VK_SUCCESS) {
        const auto &p = session->properties;
        bool coherent = info->memoryTypeIndex < p.memoryTypeCount &&
            (p.memoryTypes[info->memoryTypeIndex].propertyFlags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        session->allocations[*out] = {info->allocationSize, coherent};
    }
    return r;
}

void FreeMemory(VkDevice dev, VkDeviceMemory memory, const VkAllocationCallbacks *allocator) {
    session->unmap(memory);
    session->allocations.erase(memory);
    nextFreeMemory(dev, memory, allocator);
}

VkResult MapMemory(VkDevice dev, VkDeviceMemory memory, VkDeviceSize offset, VkDeviceSize size,
                   VkMemoryMapFlags flags, void **out) {
    auto r = nextMapMemory(dev, memory, offset, size, flags, out);
    if (r == VK_SUCCESS) {
        auto &s = *session;
        auto it = s.allocations.find(memory);
        size_t index = s.mappings.size();
        s.mappings.push_back({});
        if (it != s.allocations.end() && it->second.coherent && offset < it->second.size) {
            auto &a = it->second;
            a.index = index;
            if (size == VK_WHOLE_SIZE) size = a.size - offset;
            if (size <= a.size - offset) s.mappings[index] = {static_cast<unsigned char *>(*out), size};
        }
    }
    return r;
}

void UnmapMemory(VkDevice dev, VkDeviceMemory memory) {
    session->unmap(memory);
    nextUnmapMemory(dev, memory);
}

VkResult QueueSubmit(VkQueue q, uint32_t count, const VkSubmitInfo *infos, VkFence fence) {
    auto &s = *session;
    if (s.submit < 33) s.transfer();
    VkResult r = nextQueueSubmit(q, count, infos, fence);
    if (r == VK_SUCCESS) s.finish();
    else s.fail("submit failed");
    ++s.submit;
    return r;
}

VkResult QueueWaitIdle(VkQueue q) {
    auto r = nextQueueWaitIdle(q);
    if (r == VK_SUCCESS && session->submit == 33) {
        session->transfer();
        session->finish();
    }
    return r;
}

PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction next) {
    if (!next) return nullptr;
#define MATCH(fn) if (!std::strcmp(name, "vk" #fn)) return reinterpret_cast<PFN_vkVoidFunction>(fn);
    HOOKS(MATCH)
#undef MATCH
    return next;
}

PFN_vkVoidFunction deviceProc(VkDevice handle, const char *name) {
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    return handle ? intercept(name, getDevice(handle, name)) : nullptr;
}

// The reference recorder advertises a 256-byte uniform alignment. SNL
// computes each dynamic offset from this value, so a native 16-byte Mesa
// alignment would give the same bytes a different meaning on playback.
void uniformAlignment(VkPhysicalDeviceProperties &properties) {
    auto &alignment = properties.limits.minUniformBufferOffsetAlignment;
    if (alignment < 256) alignment = 256;
}

void properties(VkPhysicalDevice gpu, VkPhysicalDeviceProperties *out) {
    auto next = reinterpret_cast<PFN_vkGetPhysicalDeviceProperties>(
        getInstance(instance, "vkGetPhysicalDeviceProperties"));
    next(gpu, out);
    uniformAlignment(*out);
}

void properties2(VkPhysicalDevice gpu, VkPhysicalDeviceProperties2 *out) {
    auto next = reinterpret_cast<PFN_vkGetPhysicalDeviceProperties2>(
        getInstance(instance, "vkGetPhysicalDeviceProperties2"));
    next(gpu, out);
    uniformAlignment(out->properties);
}

PFN_vkVoidFunction physicalHook(const char *name, PFN_vkVoidFunction next) {
    if (next && !std::strcmp(name, "vkGetPhysicalDeviceProperties"))
        return reinterpret_cast<PFN_vkVoidFunction>(properties);
    if (next && !std::strcmp(name, "vkGetPhysicalDeviceProperties2"))
        return reinterpret_cast<PFN_vkVoidFunction>(properties2);
    return next;
}

PFN_vkVoidFunction instanceProc(VkInstance handle, const char *name) {
    if (!std::strcmp(name, "vkGetInstanceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(instanceProc);
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    if (!std::strcmp(name, "vkCreateInstance")) return reinterpret_cast<PFN_vkVoidFunction>(createInstance);
    if (!handle) return nullptr;
    if (!std::strcmp(name, "vkDestroyInstance")) return reinterpret_cast<PFN_vkVoidFunction>(destroyInstance);
    if (!std::strcmp(name, "vkCreateDevice")) return reinterpret_cast<PFN_vkVoidFunction>(createDevice);
    return physicalHook(name, intercept(name, getInstance(handle, name)));
}

PFN_vkVoidFunction physicalProc(VkInstance handle, const char *name) {
    return getPhysical ? physicalHook(name, getPhysical(handle, name)) : nullptr;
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
