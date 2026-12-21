// Native replay of trusted headless, single-GPU Carbon recordings.
// Never use a trace pointer as a host address or as a live Vulkan handle.
#pragma once
#include <vulkan/vulkan.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iterator>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <unistd.h>
#include <unordered_map>
#include <vector>
#include "addresses.hpp"
#include "immutable_samplers.hpp"
#include "push_template.hpp"

struct Stream {
    using U = uint64_t;
    using Byte = unsigned char;
    struct DescriptorWrite {
        std::vector<Byte> recorded, generated;
    };
    struct Mapping {
        VkDeviceMemory memory;
        Byte *base;
        U size;
        std::map<U, DescriptorWrite> descriptors;
    };
    // Both the VkInstance and its physical device dispatch via that instance.
    std::unordered_map<U, VkInstance> instanceOf;
    void retire(VkInstance inst) {
        for (auto it = instanceOf.begin(); it != instanceOf.end();) {
            if (it->second == inst)
                it = instanceOf.erase(it);
            else
                ++it;
        }
    }
    // Child dispatchables resolve through the VkDevice that created them.
    // A CTS process can keep the default device alive while using a second
    // one with a different set of enabled features.
    std::unordered_map<U, VkDevice> owners;
    std::unordered_map<VkDevice, VkPhysicalDevice> physicalDevices;
    std::unordered_map<VkCommandBuffer, VkCommandPool> primaryBuffers;
    void forgetPrimaries(VkDevice device, VkCommandPool pool = VK_NULL_HANDLE) {
        for (auto it = primaryBuffers.begin(); it != primaryBuffers.end();) {
            auto owner = owners.find(uint64_t(it->first));
            if (owner != owners.end() && owner->second == device && (!pool || pool == it->second)) {
                owners.erase(owner);
                it = primaryBuffers.erase(it);
            } else {
                ++it;
            }
        }
    }
    // Recorded POSIX fd numbers are tokens, never descriptors in this process.
    // Keep one live export until its token is reused or its allocation retires.
    struct Descriptor {
        int fd = -1;
        Descriptor() = default;
        Descriptor(const Descriptor &) = delete;
        Descriptor &operator=(const Descriptor &) = delete;
        ~Descriptor() {
            if (fd >= 0)
                close(fd);
        }
    };
    struct Export {
        VkDevice device;
        VkDeviceMemory memory;
        Descriptor descriptor;
    };
    std::unordered_map<int, Export> exports;
    void forgetExports(VkDevice device, VkDeviceMemory memory = VK_NULL_HANDLE) {
        for (auto it = exports.begin(); it != exports.end();) {
            if (it->second.device == device && (!memory || it->second.memory == memory))
                it = exports.erase(it);
            else
                ++it;
        }
    }
    int *exportFd(VkDevice device, const VkMemoryGetFdInfoKHR *info, int token) {
        require(info && info->sType == VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR &&
                    info->handleType == VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT &&
                    info->memory && token >= 0, "unsupported memory fd export");
        exports.erase(token);
        auto &out = exports[token];
        out.device = device;
        out.memory = info->memory;
        return &out.descriptor.fd;
    }
    void importFd(VkDevice device, const VkMemoryAllocateInfo *info, Descriptor &copy) {
        auto node = static_cast<const VkBaseInStructure *>(info->pNext);
        for (; node; node = node->pNext) {
            if (node->sType != VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR)
                continue;
            auto in = reinterpret_cast<VkImportMemoryFdInfoKHR *>(const_cast<VkBaseInStructure *>(node));
            require(copy.fd < 0 && in->fd >= 0 &&
                        in->handleType == VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT,
                    "unsupported memory fd import");
            const Export *source = nullptr;
            auto match = exports.find(in->fd);
            if (match != exports.end()) {
                source = &match->second;
            } else {
                // dup() and SCM_RIGHTS are outside Vulkan and absent from Carbon.
                // An unknown token is safe only for one unambiguous allocation.
                for (const auto &entry : exports) {
                    const auto &candidate = entry.second;
                    if (candidate.device != device)
                        continue;
                    require(!source || source->memory == candidate.memory, "ambiguous memory fd");
                    source = &candidate;
                }
            }
            require(source && source->device == device, "unresolved memory fd");
            copy.fd = fcntl(source->descriptor.fd, F_DUPFD_CLOEXEC, 0);
            require(copy.fd >= 0, "cannot duplicate memory fd");
            in->fd = copy.fd;
        }
    }
    void retire(VkDevice device) {
        physicalDevices.erase(device);
        descriptorProperties.erase(device);
        forgetExports(device);
        forgetPrimaries(device);
        for (auto it = owners.begin(); it != owners.end();) {
            if (it->second == device)
                it = owners.erase(it);
            else
                ++it;
        }
    }
    Addresses addresses;
    SamplerBindings samplerBindings;
    PushTemplates pushTemplates;
    std::unordered_map<VkPipelineLayout, VkPushConstantRange> singlePushRange;
    void saveRange(VkPipelineLayout layout, const VkPipelineLayoutCreateInfo *info) {
        singlePushRange.erase(layout);
        if (info && info->pushConstantRangeCount == 1 && info->pPushConstantRanges) {
            auto range = info->pPushConstantRanges[0];
            if (range.stageFlags == VK_SHADER_STAGE_COMPUTE_BIT && range.size == sizeof(uint32_t))
                singlePushRange.emplace(layout, range);
        }
    }
    // The pipeline layout itself doesn't specify vertex bindings. Keep only
    // the evidence from live pipelines, including ambiguous ones.
    struct VertexBinding {
        VkPipelineLayout layout;
        uint32_t unit;
    };
    std::unordered_map<VkPipeline, VertexBinding> vertexBindings;
    void saveVertexBinding(VkPipeline pipeline, const VkGraphicsPipelineCreateInfo &info) {
        auto &binding = vertexBindings[pipeline];
        binding = {info.layout, UINT32_MAX};
        auto vi = info.pVertexInputState;
        if (!vi || vi->vertexBindingDescriptionCount != 1 || !vi->pVertexBindingDescriptions ||
            !vi->vertexAttributeDescriptionCount || !vi->pVertexAttributeDescriptions)
            return;
        if (auto dyn = info.pDynamicState) {
            for (uint32_t i = 0; i < dyn->dynamicStateCount; ++i)
                if (!dyn->pDynamicStates || dyn->pDynamicStates[i] == VK_DYNAMIC_STATE_VERTEX_INPUT_EXT)
                    return;
        }
        auto unit = vi->pVertexBindingDescriptions[0].binding;
        for (uint32_t i = 0; i < vi->vertexAttributeDescriptionCount; ++i)
            if (vi->pVertexAttributeDescriptions[i].binding != unit)
                return;
        binding.unit = unit;
    }
    void forgetLayout(VkPipelineLayout layout) {
        singlePushRange.erase(layout);
        for (auto it = vertexBindings.begin(); it != vertexBindings.end();) {
            if (it->second.layout == layout)
                it = vertexBindings.erase(it);
            else
                ++it;
        }
    }
    // Carbon may omit VkIndirectCommandsTokenDataEXT. Recover it only when
    // the layout, token offsets and corresponding pipeline state agree.
    void recoverToken(const VkIndirectCommandsLayoutCreateInfoEXT *info) {
        require(info && info->sType == VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_CREATE_INFO_EXT &&
                !info->flags && !info->pNext && info->pipelineLayout &&
                info->pTokens, "unsupported indirect layout");
        // A portable capture binds the VBO separately. The generated draw
        // retains its offset and stride in the original indirect buffer.
        if (info->tokenCount == 1) {
            const auto &draw = info->pTokens[0];
            require(info->shaderStages == (VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT) &&
                    draw.sType == VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_TOKEN_EXT && !draw.pNext &&
                    draw.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_DRAW_EXT &&
                    draw.offset == sizeof(VkBindVertexBufferIndirectCommandEXT) &&
                    info->indirectStride == draw.offset + sizeof(VkDrawIndirectCommand),
                    "unsupported indirect draw");
            return;
        }
        require(info->tokenCount == 2, "unsupported indirect token count");
        auto tokens = const_cast<VkIndirectCommandsLayoutTokenEXT *>(info->pTokens);
        for (unsigned i = 0; i < 2; ++i)
            require(tokens[i].sType == VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_TOKEN_EXT &&
                    !tokens[i].pNext, "invalid indirect token header");
        if (tokens[0].type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_VERTEX_BUFFER_EXT) {
            constexpr auto size = sizeof(VkBindVertexBufferIndirectCommandEXT);
            require(info->shaderStages == (VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT) &&
                    info->indirectStride == size + sizeof(VkDrawIndirectCommand) &&
                    !tokens[0].offset && tokens[1].type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_DRAW_EXT &&
                    tokens[1].offset == size, "unsupported vertex draw layout");
            if (auto given = tokens[0].data.pVertexBuffer) {
                require(given->vertexBindingUnit < 16, "unsupported vertex binding unit");
                return;
            }
            uint32_t unit = UINT32_MAX;
            for (const auto &entry : vertexBindings) {
                const auto &binding = entry.second;
                if (binding.layout != info->pipelineLayout)
                    continue;
                require(binding.unit < 16 && (unit == UINT32_MAX || unit == binding.unit),
                        "ambiguous indirect vertex binding");
                unit = binding.unit;
            }
            require(unit != UINT32_MAX, "missing indirect vertex binding");
            auto data = alloc<VkIndirectCommandsVertexBufferTokenEXT>();
            data->vertexBindingUnit = unit;
            tokens[0].data.pVertexBuffer = data;
            return;
        }
        require(info->shaderStages == VK_SHADER_STAGE_COMPUTE_BIT &&
                info->indirectStride == sizeof(uint32_t) + sizeof(VkDispatchIndirectCommand),
                "unsupported indirect layout");
        auto range = singlePushRange.find(info->pipelineLayout);
        require(range != singlePushRange.end() &&
                tokens[0].type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_PUSH_CONSTANT_EXT && !tokens[0].offset &&
                tokens[1].type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_DISPATCH_EXT &&
                tokens[1].offset == range->second.size, "ambiguous indirect token");
        if (tokens[0].data.pPushConstant) {
            const auto &given = tokens[0].data.pPushConstant->updateRange;
            require(given.stageFlags == range->second.stageFlags && given.offset == range->second.offset &&
                    given.size == range->second.size, "indirect push range mismatch");
            return;
        }
        auto data = alloc<VkIndirectCommandsPushConstantTokenEXT>();
        data->updateRange = range->second;
        tokens[0].data.pPushConstant = data;
    }
    // Retire mappings on destruction. Subsequent uploads may recycle a
    // smaller subrange of an earlier staging allocation (Helios).
    std::unordered_map<U, U> originalAddress;
    void forgetAddress(U object) {
        auto it = originalAddress.find(object);
        if (it == originalAddress.end())
            return;
        addresses.forget(it->second);
        originalAddress.erase(it);
    }
    std::unordered_map<U, U> sizes;
    std::unordered_map<U, U> live;
    std::unordered_map<U, Mapping> mapped;
    std::vector<std::shared_ptr<void>> temporaries;
    std::ifstream data;
    std::vector<Byte> code;
    unsigned depth = 0, presents = 0;
    size_t position = 0, start = 0, allocated = 0;
    const char *name = "initialization";
    uint32_t op = 0;

    static void require(bool ok, const char *why) {
        if (!ok)
            throw std::runtime_error(why);
    }
    Stream(const char *calls, const char *updates) : data(updates, std::ios::binary) {
        std::ifstream f(calls, std::ios::binary | std::ios::ate);
        require(f && data && f.tellg() > 20 && f.tellg() <= (3585LL << 20), "invalid replay stream");
        code.resize(f.tellg());
        f.seekg(0);
        require(bool(f.read(reinterpret_cast<char *>(code.data()), code.size())), "short calls file");
    }
    template <class T> T peek(size_t extra = 0) const {
        require(extra <= code.size() - position && sizeof(T) <= code.size() - position - extra,
                "unexpected EOF");
        T value;
        std::memcpy(&value, code.data() + position + extra, sizeof(value));
        return value;
    }
    template <class T> T get() {
        T v = peek<T>();
        position += sizeof(T);
        return v;
    }
    void skip(U n) {
        require(n <= code.size() - position, "record past EOF");
        position += n;
    }
    void count(U n) { require(get<U>() == n, "unexpected array length"); }
    template <class T> T *alloc(U n = 1) {
        constexpr size_t limit = 64 << 20;
        require(n <= (limit - allocated) / sizeof(T) && temporaries.size() < 100000, "oversized object");
        allocated += n * sizeof(T);
        T *p = new T[n]();
        temporaries.emplace_back(p, std::default_delete<T[]>());
        return p;
    }
    const void *bytes(U n) {
        // Carbon externalizes large shader binaries both when returned by
        // vkGetShaderBinaryDataEXT and when supplied to vkCreateShadersEXT.
        // Each occurrence consumes its own size-prefixed data block.
        if (peek<U>() == UINT64_MAX) {
            skip(sizeof(U));
            uint32_t length = 0;
            require(data.read(reinterpret_cast<char *>(&length), sizeof length) && n == length,
                    "invalid external blob length");
            auto p = alloc<Byte>(n);
            require(bool(data.read(reinterpret_cast<char *>(p), n)), "short external blob");
            return p;
        }
        count(n);
        const void *p = code.data() + position;
        skip(n);
        skip((-n) & 3);
        return p;
    }
    const void *blob(U n, bool push) {
        if (!get<U>())
            return nullptr;
        auto p = bytes(n);
        if (!push)
            return p;
        auto copy = alloc<Byte>(n);
        std::memcpy(copy, p, n);
        addresses.patch(copy, n);
        return copy;
    }
    const char *string() {
        if (!get<U>())
            return nullptr;
        U n = peek<U>();
        require(n <= (1 << 20), "oversized string");
        char *p = alloc<char>(n + 1);
        std::memcpy(p, bytes(n), n);
        return p;
    }
    const char *const *strings(uint32_t n) {
        if (!get<U>())
            return nullptr;
        count(n);
        auto values = alloc<const char *>(n);
        for (uint32_t i = 0; i < n; i++)
            values[i] = string();
        return values;
    }
    std::vector<U> handles(U n) {
        require(n <= 100000, "excessive handle count");
        std::vector<U> tokens(n);
        for (auto &t : tokens)
            t = get<U>();
        return tokens;
    }
    template <class T> void bind(const std::vector<U> &tokens, const T *results) {
        for (size_t i = 0; i < tokens.size(); ++i) {
            require(results && tokens[i] && results[i], "invalid object result");
            live[tokens[i]] = U(results[i]);
        }
    }
    U lookup(U token) const {
        if (!token)
            return 0;
        auto it = live.find(token);
        if (it == live.end())
            throw std::runtime_error("unresolved handle " + std::to_string(token));
        return it->second;
    }
    template <class T, class H> T proc(const char *fn, H handle) {
        constexpr bool global = std::is_same_v<H, VkInstance> || std::is_same_v<H, VkPhysicalDevice>;
        VkDevice device{};
        VkInstance instance{};
        if constexpr (global)
            instance = instanceOf.at(U(handle));
        else
            device = owners.at(U(handle));
        require(global ? instance != nullptr : device != nullptr, "invalid Vulkan context");
        auto p = global ? vkGetInstanceProcAddr(instance, fn) : vkGetDeviceProcAddr(device, fn);
        require(p != nullptr, "entry point unavailable");
        return reinterpret_cast<T>(p);
    }

    void init() {
        auto inst = get<U>(), physical = get<U>();
        auto api = get<uint32_t>();
        create(inst, physical, api);
    }
    void create(U inst, U physical, uint32_t api) {
        VkInstance instance{};
        const char *extensions[] = {"VK_KHR_surface", "VK_EXT_headless_surface",
                                    "VK_KHR_get_physical_device_properties2", "VK_EXT_debug_utils"};
        VkApplicationInfo app{};
        app.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO;
        app.pApplicationName = "MTKCarbon";
        app.apiVersion = api;
        VkInstanceCreateInfo create{};
        create.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO;
        create.pApplicationInfo = &app;
        create.enabledExtensionCount = sizeof extensions / sizeof extensions[0];
        create.ppEnabledExtensionNames = extensions;
        require(vkCreateInstance(&create, nullptr, &instance) == VK_SUCCESS,
                "cannot create headless instance");
        VkPhysicalDevice gpu{};
        uint32_t count = 1;
        require(vkEnumeratePhysicalDevices(instance, &count, &gpu) == VK_SUCCESS && count == 1,
                "expected one physical device");
        instanceOf[U(instance)] = instance;
        instanceOf[U(gpu)] = instance;
        live[inst] = U(instance);
        live[physical] = U(gpu);
    }
    void map(U ptr, VkDeviceMemory mem, U offset, U n, void *base) {
        auto size = sizes.at(U(mem));
        require(offset <= size && base && ptr, "bad map");
        if (n == VK_WHOLE_SIZE)
            n = size - offset;
        require(n <= size - offset, "map past allocation");
        mapped[ptr] = {mem, static_cast<Byte *>(base), n, {}};
    }
    void unmap(VkDeviceMemory mem) {
        for (auto i = mapped.begin(); i != mapped.end(); ++i)
            if (i->second.memory == mem) {
                mapped.erase(i);
                break;
            }
    }
    // VUID-vkGetDescriptorEXT-descriptorType-09469 applies only to image
    // views created with a YCbCr conversion, not every combined sampler.
    std::unordered_map<VkImageView, VkFormat> convertedViews;
    void rememberConversion(VkImageView view, const VkImageViewCreateInfo &info) {
        convertedViews.erase(view);
        auto node = static_cast<const VkBaseInStructure *>(info.pNext);
        for (; node; node = node->pNext) {
            if (node->sType == VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_INFO &&
                reinterpret_cast<const VkSamplerYcbcrConversionInfo *>(node)->conversion) {
                convertedViews.emplace(view, info.format);
                break;
            }
        }
    }
    uint32_t combinedCount(VkDevice device, const VkDescriptorImageInfo *image) {
        if (!image)
            return 1;
        auto view = convertedViews.find(image->imageView);
        if (view == convertedViews.end())
            return 1;
        // Query the replay driver. The count is format-dependent and need
        // not equal the number of planes or the original driver's count.
        auto gpu = physicalDevices.at(device);
        VkPhysicalDeviceImageFormatInfo2 query{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2,
                                              nullptr, view->second, VK_IMAGE_TYPE_2D,
                                              VK_IMAGE_TILING_OPTIMAL, VK_IMAGE_USAGE_SAMPLED_BIT, 0};
        VkSamplerYcbcrConversionImageFormatProperties conversion{
            VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_IMAGE_FORMAT_PROPERTIES, nullptr, 0};
        VkImageFormatProperties2 props{VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, &conversion, {}};
        auto get = proc<PFN_vkGetPhysicalDeviceImageFormatProperties2>(
            "vkGetPhysicalDeviceImageFormatProperties2", gpu);
        require(get(gpu, &query, &props) == VK_SUCCESS && conversion.combinedImageSamplerDescriptorCount,
                "missing YCbCr descriptor count");
        return conversion.combinedImageSamplerDescriptorCount;
    }
    std::unordered_map<VkDevice, VkPhysicalDeviceDescriptorBufferPropertiesEXT> descriptorProperties;
    void checkDescriptorSize(VkDevice device, const VkDescriptorGetInfoEXT &descriptor, U n) {
        auto &p = descriptorProperties[device];
        if (!p.sType) {
            auto gpu = physicalDevices.at(device);
            p.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_BUFFER_PROPERTIES_EXT;
            VkPhysicalDeviceProperties2 info{};
            info.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
            info.pNext = &p;
            proc<PFN_vkGetPhysicalDeviceProperties2>("vkGetPhysicalDeviceProperties2", gpu)(gpu, &info);
        }
        size_t size = 0, robust = 0;
        switch (descriptor.type) {
        case VK_DESCRIPTOR_TYPE_SAMPLER: size = p.samplerDescriptorSize; break;
        case VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER: {
            auto count = combinedCount(device, descriptor.data.pCombinedImageSampler);
            require(p.combinedImageSamplerDescriptorSize <= (1u << 20) / count, "oversized combined sampler");
            size = p.combinedImageSamplerDescriptorSize * count;
            break;
        }
        case VK_DESCRIPTOR_TYPE_INPUT_ATTACHMENT: size = p.inputAttachmentDescriptorSize; break;
        case VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE: size = p.sampledImageDescriptorSize; break;
        case VK_DESCRIPTOR_TYPE_STORAGE_IMAGE: size = p.storageImageDescriptorSize; break;
        case VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER:
            size = p.uniformTexelBufferDescriptorSize;
            robust = p.robustUniformTexelBufferDescriptorSize;
            break;
        case VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER:
            size = p.storageTexelBufferDescriptorSize;
            robust = p.robustStorageTexelBufferDescriptorSize;
            break;
        case VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER:
            size = p.uniformBufferDescriptorSize;
            robust = p.robustUniformBufferDescriptorSize;
            break;
        case VK_DESCRIPTOR_TYPE_STORAGE_BUFFER:
            size = p.storageBufferDescriptorSize;
            robust = p.robustStorageBufferDescriptorSize;
            break;
        case VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR:
        case VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_NV: size = p.accelerationStructureDescriptorSize; break;
        default: break;
        }
        require(n && n <= (1u << 20) && (n == size || n == robust), "descriptor size mismatch");
    }
    // vkGetDescriptorEXT emits opaque driver data containing live addresses
    // and handles. Carbon may upload the same range again on every flush.
    // Require a single direct destination and remember both byte sequences
    // for the lifetime of this mapping. Never search unrelated host writes.
    void writeDescriptor(U token, U n, const void *recorded, const Byte *generated) {
        Mapping *destination = nullptr;
        U offset = 0;
        require(token && n && recorded && generated, "missing descriptor output");
        for (auto &[ptr, m] : mapped) {
            if (token < ptr || token - ptr >= m.size)
                continue;
            require(!destination && n <= m.size - (token - ptr), "invalid descriptor destination");
            destination = &m;
            offset = token - ptr;
        }
        require(destination, "unmapped descriptor destination");
        auto &writes = destination->descriptors;
        auto next = writes.lower_bound(offset);
        if (next != writes.end()) {
            if (next->first == offset)
                require(next->second.recorded.size() == n, "descriptor size changed");
            else
                require(next->first - offset >= n, "overlapping descriptor");
        }
        if (next != writes.begin()) {
            auto prev = std::prev(next);
            require(offset - prev->first >= prev->second.recorded.size(), "overlapping descriptor");
        }
        auto &write = writes[offset];
        auto source = static_cast<const Byte *>(recorded);
        write.recorded.assign(source, source + n);
        write.generated.assign(generated, generated + n);
        std::memcpy(destination->base + offset, generated, n);
    }
    void update() {
        auto ptr = get<U>(), offset = get<U>(), length = get<U>();
        auto &m = mapped.at(ptr);
        bool external = length == UINT64_MAX;
        if (external) {
            uint32_t n = 0;
            require(bool(data.read(reinterpret_cast<char *>(&n), 4)), "missing external update");
            length = n;
        }
        require(offset <= m.size && length <= m.size - offset, "update past mapping");
        Byte *target = m.base + offset;
        if (external) {
            // A capture layer may track writes by protecting mapped pages.
            // read(2) cannot fault these in like a CPU store. Stage the bytes
            // and copy to the mapping from userspace, as for inline updates.
            char chunk[16384];
            for (U pos = 0; pos < length;) {
                size_t n = std::min<U>(length - pos, sizeof chunk);
                require(bool(data.read(chunk, n)), "short external data");
                std::memcpy(target + pos, chunk, n);
                pos += n;
            }
        } else {
            const auto *from = code.data() + position;
            skip(length);
            skip((-length) & 3);
            std::memcpy(target, from, length);
        }
        // Verify even partial uploads against the recorded descriptor. Apply
        // ordinary address relocation only to complete slots outside it.
        U cursor = offset;
        for (const auto &[pos, write] : m.descriptors) {
            if (pos >= offset + length)
                break;
            U begin = std::max(pos, offset);
            U end = std::min(pos + write.recorded.size(), offset + length);
            if (begin >= end)
                continue;
            if (cursor < begin)
                addresses.patch(m.base + cursor, begin - cursor);
            require(!std::memcmp(m.base + begin, write.recorded.data() + (begin - pos), end - begin),
                    "descriptor upload mismatch");
            std::memcpy(m.base + begin, write.generated.data() + (begin - pos), end - begin);
            cursor = end + ((offset - end) & 7);
        }
        if (cursor < offset + length)
            addresses.patch(m.base + cursor, offset + length - cursor);
    }
    // Queries produce values for the original application, which no longer
    // runs. Their results do not produce any Vulkan object used in replay.
    void other(uint32_t opcode) {
        using I = uint32_t;
        auto q = [this](size_t p) { return peek<U>(p - 4); };
        auto i = [this](size_t p) { return peek<I>(p - 4); };
        auto end = [this](U size) {
            require(size >= 4 && size <= 64 << 20, "query size");
            skip(size - 4);
        };
        switch (opcode) {
        case 0x04020001:
        case 0x04020002:
            if (i(56) == 128) {
                U count = q(60);
                require(count && count <= 4096, "sparse requirement count");
                end(72 + 60 * count);
            } else
                end(60);
            break;
        case 0x04020003:
            update();
            break;
        case 0x0400010e: // vkEnumeratePhysicalDeviceGroups, one group/one GPU
            require(!i(28) && i(32) == 1, "unexpected physical device group count");
            if (q(20)) {
                require(q(36) == 1 && i(44) == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_GROUP_PROPERTIES &&
                        !q(48) && i(56) == 1 && q(60) == VK_MAX_DEVICE_GROUP_SIZE && lookup(q(68)),
                        "unsupported physical device group");
                end(328);
            } else
                end(36);
            break;
        case 0x04000002: // vkEnumeratePhysicalDevices, repeated after initialization
            require(!i(28) && i(32) == 1, "unexpected physical device count");
            if (q(20)) {
                require(q(36) == 1 && lookup(q(44)), "unknown physical device");
                end(52);
            } else
                end(36);
            break;
        case 0x04000005:
            end(888);
            break; // vkGetPhysicalDeviceProperties on vkmark
        case 0x04000006:
            end(q(20) ? 40 + 24 * q(32) : 32);
            break;
        case 0x04000007:
            end(492);
            break;
        case 0x04000008: // vkGetPhysicalDeviceFeatures
            end(240);
            break;
        case 0x04000009:
            end(36);
            break;
        case 0x0400000a:
            end(76);
            break;
        case 0x04000010: // vkEnumerateDeviceExtensionProperties
            require(!q(12), "layer-specific device extensions not supported");
            if (q(28)) {
                require(q(44) <= 4096, "too many enumerated device extensions");
                end(52 + 268 * q(44));
            } else
                end(44);
            break;
        case 0x0400001c:
        case 0x0400001e:
            end(48);
            break;
        case 0x04000020:
            end(q(28) ? 48 + 48 * q(40) : 40);
            break;
        case 0x04000021:
            end(q(40) ? 60 + 20 * q(52) : 52);
            break;
        case 0x0400003f: // vkGetPipelineCacheData, cache contents have no side effects
            require(q(20) && !i(36), "failed pipeline cache query");
            if (q(28)) {
                require(q(40) == q(48) && q(48) <= (64 << 20), "invalid pipeline cache length");
                end(56 + q(48));
            } else
                end(48);
            break;
        case 0x04000038:
            end(88);
            break;
        case 0x04000095:
            end(40);
            break;
        case 0x04000096:
            end(84);
            break;
        case 0x04000097:
            end(q(28) ? 52 + 8 * q(44) : 44);
            break;
        case 0x04000098:
            end(q(28) ? 52 + 4 * q(44) : 44);
            break;
        case 0x040000b2: {
            constexpr U steps[] = {80, 52, 48};
            require(i(96) < 3, "unsupported AS geometry");
            end(160 + i(64) * steps[i(96)]);
            break;
        }
        case 0x040002a3: // vkGetGeneratedCommandsMemoryRequirementsEXT (pipeline pNext)
            require(i(20) == VK_STRUCTURE_TYPE_GENERATED_COMMANDS_MEMORY_REQUIREMENTS_INFO_EXT &&
                    q(24) && i(32) == VK_STRUCTURE_TYPE_GENERATED_COMMANDS_PIPELINE_INFO_EXT &&
                    !q(36) && i(84) == VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2 && !q(88),
                    "unsupported generated commands memory query");
            end(116);
            break;
        case 0x04000279: { // vkGetShaderBinaryDataEXT
            require(q(20) && !i(36), "failed shader binary query");
            const bool hasData = q(28) != 0;
            const U length = q(40);
            end(48);
            if (hasData)
                bytes(length);
            break;
        }
        case 0x24000031:
            end(68 + q(60));
            break;
        default:
            throw std::runtime_error("unsupported or malformed opcode");
        }
    }
};
