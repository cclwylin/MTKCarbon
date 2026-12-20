// Single-device layer for source-assisted Vulkan sample regression. Source
// code supplies all live handles, buffers and synchronization. Plan entries
// contain decimal operands in vkCmd call order, never native handles.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>

#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <locale>
#include <mutex>
#include <sstream>
#include <string>
#include <tuple>
#include <unordered_map>
#include <vector>

namespace {
using Lock = std::lock_guard<std::mutex>;
using Ids = std::vector<size_t>;

struct Recording {
    bool direct = false;
    Ids ids;
};

struct Session {
    std::mutex mutex;
    std::unordered_map<VkCommandBuffer, size_t> ordinals;
    std::unordered_map<VkCommandBuffer, Recording> active;
    std::vector<Ids> submitted;
    size_t commands = 0, presents = 0;
    std::fstream plan;
    std::string marker;
    bool replay = false, failed = false, dropDraw = false;

    bool fail(const char *why) {
        if (!failed) std::fprintf(stderr, "Sascha layer: %s (command %zu)\n", why, commands);
        failed = true;
        return false;
    }

    bool open() {
        const char *mode = std::getenv("SASCHA_MODE");
        const char *path = std::getenv("SASCHA_PLAN");
        const char *done = std::getenv("SASCHA_DONE");
        if (!mode || !path || !done) return fail("missing SASCHA_MODE, SASCHA_PLAN or SASCHA_DONE");
        marker = done;
        if (std::ifstream(done)) return fail("completion marker already exists");
        replay = !std::strcmp(mode, "replay");
        if (!replay && std::strcmp(mode, "record")) return fail("unknown mode");
        // Optional A/B control. Record and execute the same zero-count
        // direct draws, leaving indirect GPU data untouched.
        const char *drop = std::getenv("SASCHA_DROP_DRAW");
        dropDraw = !replay && drop && !std::strcmp(drop, "1");
        plan.imbue(std::locale::classic());
        plan.open(path, replay ? std::ios::in : std::ios::out);
        return plan.is_open() || fail("cannot open plan");
    }

    // Parse directly into the Vulkan type so unsigned offsets, signed
    // vertexOffset and 32-bit counts cannot overflow or change sign.
    template<class T>
    static bool operand(std::istream &fields, T &source, bool reducible) {
        std::string token;
        if (!(fields >> token)) return false;
        T requested{};
        const char *end = token.data() + token.size();
        auto result = std::from_chars(token.data(), end, requested);
        if (result.ec != std::errc{} || result.ptr != end ||
            (requested != source && (!reducible || requested > source))) return false;
        source = requested;
        return true;
    }

    template<class... Args>
    void command(VkCommandBuffer cb, const char *kind, unsigned reduceMask, Args &...args) {
        Lock lock(mutex);
        if (failed) return;
        // Ordinals come from first appearance among tracked vkCmd calls.
        // Retain them across rerecordings, matching handles in the trace.
        auto id = ordinals.emplace(cb, ordinals.size()).first->second;
        auto &recording = active[cb];
        if (!recording.direct) {
            recording.ids.push_back(id);
            recording.direct = true;
        }
        ++commands;
        if (!replay) {
            plan << kind << ' ' << id;
            ((plan << ' ' << args), ...);
            if (!(plan << '\n')) fail("cannot write plan");
            return;
        }

        std::string row, name, tail;
        if (!std::getline(plan, row)) { fail("missing plan row"); return; }
        std::istringstream fields(row);
        fields.imbue(std::locale::classic());
        auto values = std::make_tuple(args...);
        unsigned bit = 1;
        auto read = [&](auto &value) {
            bool allowed = (reduceMask & bit) != 0;
            bit <<= 1;
            return operand(fields, value, allowed);
        };
        if (!(fields >> name) || name != kind || !operand(fields, id, false) ||
            !std::apply([&](auto &...v) { return (read(v) && ...); }, values) || fields >> tail) {
            fail("operand, command type or command buffer mismatch");
            return;
        }
        // Apply only after all fields in the row passed validation.
        std::tie(args...) = values;
    }

    void include(Ids &ids, VkCommandBuffer cb) const {
        auto it = active.find(cb);
        if (it != active.end())
            ids.insert(ids.end(), it->second.ids.begin(), it->second.ids.end());
    }

    void finish() {
        if (failed) return;
        if (replay) {
            std::string extra;
            if (std::getline(plan, extra) || !plan.eof()) { fail("extra or unreadable plan row"); return; }
            plan.clear();
        }
        plan.close();
        if (!plan) { fail("cannot close plan"); return; }
        std::ofstream out(marker);
        out.imbue(std::locale::classic());
        out << "{\"commands\":" << commands << ",\"submits\":" << submitted.size()
            << ",\"presents\":" << presents << ",\"submitted\":[";
        for (size_t i = 0; i < submitted.size(); ++i) {
            if (i) out << ',';
            out << '[';
            const auto &ids = submitted[i];
            for (size_t j = 0; j < ids.size(); ++j) {
                if (j) out << ',';
                out << ids[j];
            }
            out << ']';
        }
        out << "]}\n";
        out.close();
        if (!out) fail("cannot write completion marker");
    }
};

Session *session;
VkInstance instance;
PFN_vkGetInstanceProcAddr getInstance;
PFN_vkGetDeviceProcAddr getDevice;
PFN_GetPhysicalDeviceProcAddr getPhysical;
#define HOOKS(F) F(DestroyDevice) F(BeginCommandBuffer) F(CmdExecuteCommands) \
                 F(CmdDraw) F(CmdDrawIndexed) F(CmdDrawIndirect) F(CmdDrawIndexedIndirect) \
                 F(CmdDispatch) F(CmdDispatchIndirect) F(CmdTraceRaysKHR) F(CmdDrawMeshTasksEXT) \
                 F(QueueSubmit) F(QueueSubmit2) F(QueueSubmit2KHR) F(QueuePresentKHR)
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
    if (!create) return VK_ERROR_INITIALIZATION_FAILED;
    auto *s = new Session;
    if (!s->open()) { delete s; return VK_ERROR_INITIALIZATION_FAILED; }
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
    session->finish();
    delete session;
    session = nullptr;
    nextDestroyDevice(dev, allocator);
}

VkResult BeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *info) {
    VkResult r = nextBeginCommandBuffer(cb, info);
    if (r == VK_SUCCESS) {
        Lock lock(session->mutex);
        session->active[cb] = {};
    }
    return r;
}

void CmdExecuteCommands(VkCommandBuffer cb, uint32_t n, const VkCommandBuffer *secondary) {
    {
        Lock lock(session->mutex);
        auto &ids = session->active[cb].ids;
        for (uint32_t i = 0; i < n; ++i) session->include(ids, secondary[i]);
    }
    nextCmdExecuteCommands(cb, n, secondary);
}

// Bits 0 and 1 allow lower element and instance counts. Offsets and
// indirect buffer identities are always taken from the source application.
void CmdDraw(VkCommandBuffer cb, uint32_t n, uint32_t instances, uint32_t vertex, uint32_t first) {
    if (session->dropDraw) n = 0;
    session->command(cb, "Draw", 3, n, instances, vertex, first);
    nextCmdDraw(cb, n, instances, vertex, first);
}

void CmdDrawIndexed(VkCommandBuffer cb, uint32_t n, uint32_t instances, uint32_t index,
                    int32_t vertex, uint32_t first) {
    if (session->dropDraw) n = 0;
    session->command(cb, "DrawIndexed", 3, n, instances, index, vertex, first);
    nextCmdDrawIndexed(cb, n, instances, index, vertex, first);
}

void CmdDrawIndirect(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize offset, uint32_t n, uint32_t stride) {
    session->command(cb, "DrawIndirect", 2, offset, n, stride);
    nextCmdDrawIndirect(cb, buffer, offset, n, stride);
}

void CmdDrawIndexedIndirect(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize offset, uint32_t n, uint32_t stride) {
    session->command(cb, "DrawIndexedIndirect", 2, offset, n, stride);
    nextCmdDrawIndexedIndirect(cb, buffer, offset, n, stride);
}

// Dispatch dimensions must match exactly. Reductions could leave output
// buffers uninitialized when consumed by later commands.
void CmdDispatch(VkCommandBuffer cb, uint32_t x, uint32_t y, uint32_t z) {
    session->command(cb, "Dispatch", 0, x, y, z);
    nextCmdDispatch(cb, x, y, z);
}

void CmdDispatchIndirect(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize offset) {
    session->command(cb, "DispatchIndirect", 0, offset);
    nextCmdDispatchIndirect(cb, buffer, offset);
}

// Device addresses in the shader binding tables are specific to the
// executing application. Match only the launch extent and forward all
// four live regions unchanged.
void CmdTraceRaysKHR(VkCommandBuffer cb, const VkStridedDeviceAddressRegionKHR *raygen,
                     const VkStridedDeviceAddressRegionKHR *miss,
                     const VkStridedDeviceAddressRegionKHR *hit,
                     const VkStridedDeviceAddressRegionKHR *callable,
                     uint32_t width, uint32_t height, uint32_t depth) {
    session->command(cb, "TraceRaysKHR", 0, width, height, depth);
    nextCmdTraceRaysKHR(cb, raygen, miss, hit, callable, width, height, depth);
}

void CmdDrawMeshTasksEXT(VkCommandBuffer cb, uint32_t x, uint32_t y, uint32_t z) {
    session->command(cb, "DrawMeshTasksEXT", 0, x, y, z);
    nextCmdDrawMeshTasksEXT(cb, x, y, z);
}

void collect(Ids &ids, const VkSubmitInfo &info) {
    for (uint32_t i = 0; i < info.commandBufferCount; ++i)
        session->include(ids, info.pCommandBuffers[i]);
}

void collect(Ids &ids, const VkSubmitInfo2 &info) {
    for (uint32_t i = 0; i < info.commandBufferInfoCount; ++i)
        session->include(ids, info.pCommandBufferInfos[i].commandBuffer);
}

template<class Next, class Info>
VkResult submit(Next next, VkQueue queue, uint32_t n, const Info *infos, VkFence fence) {
    Ids ids;
    {
        Lock lock(session->mutex);
        for (uint32_t i = 0; i < n; ++i) collect(ids, infos[i]);
    }
    VkResult r = next(queue, n, infos, fence);
    Lock lock(session->mutex);
    if (r == VK_SUCCESS) session->submitted.push_back(std::move(ids));
    else session->fail("submit failed");
    return r;
}

VkResult QueueSubmit(VkQueue q, uint32_t n, const VkSubmitInfo *infos, VkFence fence) {
    return submit(nextQueueSubmit, q, n, infos, fence);
}

VkResult QueueSubmit2(VkQueue q, uint32_t n, const VkSubmitInfo2 *infos, VkFence fence) {
    return submit(nextQueueSubmit2, q, n, infos, fence);
}

VkResult QueueSubmit2KHR(VkQueue q, uint32_t n, const VkSubmitInfo2 *infos, VkFence fence) {
    return submit(nextQueueSubmit2KHR, q, n, infos, fence);
}

VkResult QueuePresentKHR(VkQueue queue, const VkPresentInfoKHR *info) {
    VkResult r = nextQueuePresentKHR(queue, info);
    Lock lock(session->mutex);
    if (r == VK_SUCCESS || r == VK_SUBOPTIMAL_KHR) ++session->presents;
    else session->fail("present failed");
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

PFN_vkVoidFunction instanceProc(VkInstance handle, const char *name) {
    if (!std::strcmp(name, "vkGetInstanceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(instanceProc);
    if (!std::strcmp(name, "vkGetDeviceProcAddr")) return reinterpret_cast<PFN_vkVoidFunction>(deviceProc);
    if (!std::strcmp(name, "vkCreateInstance")) return reinterpret_cast<PFN_vkVoidFunction>(createInstance);
    if (!handle) return nullptr;
    if (!std::strcmp(name, "vkDestroyInstance")) return reinterpret_cast<PFN_vkVoidFunction>(destroyInstance);
    if (!std::strcmp(name, "vkCreateDevice")) return reinterpret_cast<PFN_vkVoidFunction>(createDevice);
    return intercept(name, getInstance(handle, name));
}

PFN_vkVoidFunction physicalProc(VkInstance handle, const char *name) {
    return getPhysical ? getPhysical(handle, name) : nullptr;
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
