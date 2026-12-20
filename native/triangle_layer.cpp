// A first-frame recorder for Sascha Willems' GLSL triangle on Linux x86-64.
// Two submits: staging copies, then indexed draw. Only export a complete
// frame after successful presentation. No trace or application file is read.
#define VK_NO_PROTOTYPES
#include <vulkan/vk_layer.h>

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "This layer requires a little-endian host"
#endif

namespace {
// Private binary handoff to the encoder, with no pointers or Vulkan handles.
// The consumer also checks the SPIR-V digests before using either module.
struct Payload {
    uint32_t width, height;
    float clear[4];
    uint32_t count, vertBytes, fragBytes;
    float vertices[3][6];
    uint32_t indices[3];
    float uniforms[3][16];
    unsigned char vert[1372], frag[500];
};
static_assert(sizeof(Payload) == 2184);

enum class Step {
    Upload, CopyVertices, CopyIndices, EndUpload, SubmitUpload,
    Acquire, Begin, Pass, Viewport, Scissor, Descriptor, Pipeline,
    Vertex, Index, Draw, EndPass, End, Submit, Present, Done, Failed
};
struct Buffer {
    VkBuffer handle;
    VkDeviceMemory memory;
    const void *mapped;
    bool bound;
};

struct Capture {
    Payload data{};
    Step step = Step::Upload;
    const char *path = std::getenv("MTK_TRIANGLE_LOG");
    VkSwapchainKHR swapchain{};
    VkRenderPass pass{};
    VkPipelineLayout layout{};
    VkPipeline pipeline{};
    VkShaderModule shaders[2]{};
    VkDescriptorSet descriptors[2]{};
    VkCommandBuffer command{};
    VkSemaphore available{}, finished{};
    uint32_t image{};
    // Slots 0,2 are staging sources, slots 1,3 are their destinations,
    // slots 4,5 are the two persistently mapped uniform buffers. Staging
    // handles may be recycled for the uniforms once the upload is done.
    Buffer buffers[6]{};
    unsigned created = 0, modules = 0, sets = 0;
    unsigned selected = 0;

    bool active() const { return step != Step::Failed && step != Step::Done; }

    bool check(bool ok, const char *function) {
        if (!active()) return false;
        if (!ok) {
            std::fprintf(stderr, "Triangle recorder: unsupported %s at step %u\n",
                         function, static_cast<unsigned>(step));
            step = Step::Failed;
        }
        return ok;
    }

    bool advance(Step expected, Step next, VkCommandBuffer cb, bool ok, const char *function) {
        if (!check(step == expected && command == cb && ok, function)) return false;
        step = next;
        return true;
    }

    void save() {
        FILE *file = std::fopen(path, "wbx");
        if (!file) { std::perror("Triangle recorder output"); return; }
        bool ok = std::fwrite(&data, 1, sizeof data, file) == sizeof data;
        if (std::fclose(file) || !ok) std::fprintf(stderr, "Triangle recorder: incomplete output\n");
    }
};

std::mutex mutex;
using Lock = std::lock_guard<std::mutex>;
Capture *session;
VkInstance instance;
PFN_vkGetInstanceProcAddr getInstance;
PFN_vkGetDeviceProcAddr getDevice;
PFN_GetPhysicalDeviceProcAddr getPhysical;
#define HOOKS(F) F(DestroyDevice) F(CreateSwapchainKHR) F(CreateRenderPass) \
    F(CreateBuffer) F(BindBufferMemory) F(MapMemory) F(UnmapMemory) F(FreeMemory) \
    F(UpdateDescriptorSets) F(CreateShaderModule) F(CreateGraphicsPipelines) \
    F(BeginCommandBuffer) F(CmdCopyBuffer) F(AcquireNextImageKHR) F(CmdBeginRenderPass) \
    F(CmdSetViewport) F(CmdSetScissor) F(CmdBindDescriptorSets) F(CmdBindPipeline) \
    F(CmdBindVertexBuffers) F(CmdBindIndexBuffer) F(CmdDrawIndexed) F(CmdDraw) \
    F(CmdEndRenderPass) F(EndCommandBuffer) F(QueueSubmit) F(QueuePresentKHR)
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
    auto *s = new Capture;
    if (!s->path || !*s->path) { delete s; return VK_ERROR_INITIALIZATION_FAILED; }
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
    if (session->active()) session->check(false, "incomplete frame");
    delete session;
    session = nullptr;
    nextDestroyDevice(dev, allocator);
}

VkResult CreateSwapchainKHR(VkDevice d, const VkSwapchainCreateInfoKHR *info,
                            const VkAllocationCallbacks *a, VkSwapchainKHR *out) {
    VkResult r = nextCreateSwapchainKHR(d, info, a, out);
    Lock lock(mutex);
    auto &s = *session;
    if (s.check(r == VK_SUCCESS && !s.swapchain && info->imageFormat == VK_FORMAT_R8G8B8A8_UNORM &&
                info->imageArrayLayers == 1 && info->imageExtent.width == 160 &&
                info->imageExtent.height == 90, __func__)) {
        s.swapchain = *out;
        s.data.width = info->imageExtent.width;
        s.data.height = info->imageExtent.height;
    }
    return r;
}

VkResult CreateRenderPass(VkDevice d, const VkRenderPassCreateInfo *info,
                          const VkAllocationCallbacks *a, VkRenderPass *out) {
    VkResult r = nextCreateRenderPass(d, info, a, out);
    Lock lock(mutex);
    const auto *p = info->pAttachments;
    if (session->check(r == VK_SUCCESS && !session->pass && info->attachmentCount == 2 &&
        p[0].format == VK_FORMAT_R8G8B8A8_UNORM && p[1].format == VK_FORMAT_D32_SFLOAT_S8_UINT &&
        p[0].loadOp == VK_ATTACHMENT_LOAD_OP_CLEAR && p[1].loadOp == VK_ATTACHMENT_LOAD_OP_CLEAR &&
        p[0].finalLayout == VK_IMAGE_LAYOUT_PRESENT_SRC_KHR && info->subpassCount == 1 &&
        info->pSubpasses->colorAttachmentCount == 1 &&
        info->pSubpasses->pColorAttachments->attachment == 0 &&
        info->pSubpasses->pDepthStencilAttachment &&
        info->pSubpasses->pDepthStencilAttachment->attachment == 1, __func__))
        session->pass = *out;
    return r;
}

constexpr VkDeviceSize sizes[] = {72, 72, 12, 12, 192, 192};
constexpr VkBufferUsageFlags usages[] = {
    VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
    VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_VERTEX_BUFFER_BIT,
    VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
    VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_INDEX_BUFFER_BIT,
    VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT,
    VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT
};

VkResult CreateBuffer(VkDevice d, const VkBufferCreateInfo *info, const VkAllocationCallbacks *a,
                      VkBuffer *out) {
    VkResult r = nextCreateBuffer(d, info, a, out);
    Lock lock(mutex);
    auto &s = *session;
    unsigned i = s.created;
    if (s.check(r == VK_SUCCESS && i < 6 && info->size == sizes[i] && info->usage == usages[i] &&
                s.step == (i < 4 ? Step::Upload : Step::Acquire) &&
                (!i || s.buffers[i - 1].bound), __func__))
        s.buffers[s.created++].handle = *out;
    return r;
}

VkResult BindBufferMemory(VkDevice d, VkBuffer b, VkDeviceMemory mem, VkDeviceSize offset) {
    VkResult r = nextBindBufferMemory(d, b, mem, offset);
    Lock lock(mutex);
    auto &s = *session;
    if (!s.check(r == VK_SUCCESS && s.created && !offset, __func__)) return r;
    auto &buf = s.buffers[s.created - 1];
    bool staging = s.created == 1 || s.created == 3;
    if (s.check(buf.handle == b && !buf.bound && !buf.mapped &&
                (!staging || buf.memory == mem), __func__)) {
        buf.bound = true;
        buf.memory = mem;
    }
    return r;
}

VkResult MapMemory(VkDevice d, VkDeviceMemory mem, VkDeviceSize offset, VkDeviceSize size,
                   VkMemoryMapFlags flags, void **out) {
    VkResult r = nextMapMemory(d, mem, offset, size, flags, out);
    Lock lock(mutex);
    auto &s = *session;
    if (!s.check(r == VK_SUCCESS && s.created && !offset, __func__)) return r;
    unsigned i = s.created - 1;
    auto &buf = s.buffers[i];
    if (s.check(!buf.mapped && size == sizes[i] &&
                ((i >= 4 && buf.bound && buf.memory == mem) ||
                 ((i == 0 || i == 2) && !buf.bound && !buf.memory)), __func__)) {
        buf.memory = mem;
        buf.mapped = *out;
    }
    return r;
}

void UnmapMemory(VkDevice d, VkDeviceMemory mem) {
    {
        Lock lock(mutex);
        auto &s = *session;
        // Upload memory is unbound at this point. The later bind and copy
        // calls must refer to these exact source allocations.
        if (s.check(s.created == 1 || s.created == 3, __func__)) {
            auto &buf = s.buffers[s.created - 1];
            if (s.check(buf.mapped && buf.memory == mem && !buf.bound, __func__)) {
                if (s.created == 1)
                    std::memcpy(s.data.vertices, buf.mapped, sizeof s.data.vertices);
                else
                    std::memcpy(s.data.indices, buf.mapped, sizeof s.data.indices);
                buf.mapped = nullptr;
            }
        }
    }
    nextUnmapMemory(d, mem);
}

void FreeMemory(VkDevice d, VkDeviceMemory mem, const VkAllocationCallbacks *a) {
    {
        Lock lock(mutex);
        for (auto &buf : session->buffers) {
            if (buf.memory == mem && buf.mapped) {
                session->check(false, __func__);
                buf.mapped = nullptr;
            }
        }
    }
    nextFreeMemory(d, mem, a);
}

void UpdateDescriptorSets(VkDevice d, uint32_t n, const VkWriteDescriptorSet *writes,
                          uint32_t copies, const VkCopyDescriptorSet *copyInfos) {
    nextUpdateDescriptorSets(d, n, writes, copies, copyInfos);
    Lock lock(mutex);
    auto &s = *session;
    if (s.check(n == 1 && !copies && s.created == 6 && s.sets < 2 &&
                writes->descriptorCount == 1 && !writes->dstBinding && !writes->dstArrayElement &&
                writes->descriptorType == VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER &&
                writes->pBufferInfo->buffer == s.buffers[4 + s.sets].handle &&
                !writes->pBufferInfo->offset && writes->pBufferInfo->range == 192, __func__))
        s.descriptors[s.sets++] = writes->dstSet;
}

VkResult CreateShaderModule(VkDevice d, const VkShaderModuleCreateInfo *info,
                            const VkAllocationCallbacks *a, VkShaderModule *out) {
    VkResult r = nextCreateShaderModule(d, info, a, out);
    Lock lock(mutex);
    auto &s = *session;
    bool vertex = s.modules == 0;
    size_t required = vertex ? sizeof s.data.vert : sizeof s.data.frag;
    if (s.check(r == VK_SUCCESS && s.modules < 2 && info->codeSize == required &&
                info->pCode && info->pCode[0] == 0x07230203, __func__)) {
        std::memcpy(vertex ? s.data.vert : s.data.frag, info->pCode, required);
        (vertex ? s.data.vertBytes : s.data.fragBytes) = static_cast<uint32_t>(required);
        s.shaders[s.modules++] = *out;
    }
    return r;
}

bool matchesPipeline(const VkGraphicsPipelineCreateInfo &p, const Capture &s) {
    if (!s.pass || p.renderPass != s.pass || p.subpass || p.stageCount != 2 || !p.pStages || s.modules != 2)
        return false;
    for (unsigned i = 0; i < 2; ++i) {
        const auto &stage = p.pStages[i];
        if (stage.stage != (i ? VK_SHADER_STAGE_FRAGMENT_BIT : VK_SHADER_STAGE_VERTEX_BIT) ||
            stage.module != s.shaders[i] || stage.pSpecializationInfo || !stage.pName || std::strcmp(stage.pName, "main"))
            return false;
    }
    const auto *v = p.pVertexInputState;
    if (!v || v->vertexBindingDescriptionCount != 1 || v->vertexAttributeDescriptionCount != 2 ||
        !v->pVertexBindingDescriptions || !v->pVertexAttributeDescriptions ||
        v->pVertexBindingDescriptions->binding || v->pVertexBindingDescriptions->stride != 24 ||
        v->pVertexBindingDescriptions->inputRate != VK_VERTEX_INPUT_RATE_VERTEX) return false;
    for (unsigned i = 0; i < 2; ++i) {
        const auto &a = v->pVertexAttributeDescriptions[i];
        if (a.binding || a.location != i || a.offset != i * 12 || a.format != VK_FORMAT_R32G32B32_SFLOAT)
            return false;
    }
    auto *r = p.pRasterizationState;
    auto *z = p.pDepthStencilState;
    auto *b = p.pColorBlendState;
    return p.pInputAssemblyState && p.pInputAssemblyState->topology == VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST &&
        !p.pInputAssemblyState->primitiveRestartEnable && r && !r->rasterizerDiscardEnable &&
        r->polygonMode == VK_POLYGON_MODE_FILL && !r->cullMode && !r->depthBiasEnable &&
        p.pMultisampleState && p.pMultisampleState->rasterizationSamples == VK_SAMPLE_COUNT_1_BIT &&
        z && z->depthTestEnable && z->depthWriteEnable && z->depthCompareOp == VK_COMPARE_OP_LESS_OR_EQUAL &&
        !z->stencilTestEnable && b && b->attachmentCount == 1 && b->pAttachments && !b->pAttachments->blendEnable &&
        b->pAttachments->colorWriteMask == 15;
}

VkResult CreateGraphicsPipelines(VkDevice d, VkPipelineCache cache, uint32_t n,
                                 const VkGraphicsPipelineCreateInfo *info,
                                 const VkAllocationCallbacks *a, VkPipeline *out) {
    VkResult r = nextCreateGraphicsPipelines(d, cache, n, info, a, out);
    Lock lock(mutex);
    auto &s = *session;
    if (s.active() && s.check(r == VK_SUCCESS && n == 1 && !s.pipeline &&
                              matchesPipeline(*info, s), __func__)) {
        s.pipeline = *out;
        s.layout = info->layout;
    }
    return r;
}

VkResult BeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *info) {
    VkResult r = nextBeginCommandBuffer(cb, info);
    Lock lock(mutex);
    auto &s = *session;
    bool upload = s.step == Step::Upload;
    if (s.check(r == VK_SUCCESS && ((upload && s.created == 4 && s.buffers[3].bound) ||
                (s.step == Step::Begin && s.pipeline && s.sets == 2)), __func__)) {
        s.command = cb;
        s.step = upload ? Step::CopyVertices : Step::Pass;
    }
    return r;
}

void CmdCopyBuffer(VkCommandBuffer cb, VkBuffer src, VkBuffer dst, uint32_t n, const VkBufferCopy *p) {
    nextCmdCopyBuffer(cb, src, dst, n, p);
    Lock lock(mutex);
    auto &s = *session;
    bool vertex = s.step == Step::CopyVertices;
    unsigned i = vertex ? 0 : 2;
    s.advance(vertex ? Step::CopyVertices : Step::CopyIndices,
              vertex ? Step::CopyIndices : Step::EndUpload, cb,
              n == 1 && !p->srcOffset && !p->dstOffset && p->size == sizes[i] &&
              src == s.buffers[i].handle && dst == s.buffers[i + 1].handle, __func__);
}

VkResult AcquireNextImageKHR(VkDevice d, VkSwapchainKHR chain, uint64_t timeout, VkSemaphore sem,
                             VkFence fence, uint32_t *image) {
    auto r = nextAcquireNextImageKHR(d, chain, timeout, sem, fence, image);
    Lock lock(mutex);
    auto &s = *session;
    if (s.check((r == VK_SUCCESS || r == VK_SUBOPTIMAL_KHR) && s.step == Step::Acquire &&
                s.swapchain == chain && sem, __func__)) {
        s.available = sem;
        s.image = *image;
        s.step = Step::Begin;
    }
    return r;
}

bool entire(const VkRect2D &rect) {
    return !rect.offset.x && !rect.offset.y && rect.extent.width == session->data.width &&
        rect.extent.height == session->data.height;
}

void CmdBeginRenderPass(VkCommandBuffer cb, const VkRenderPassBeginInfo *info, VkSubpassContents contents) {
    nextCmdBeginRenderPass(cb, info, contents);
    Lock lock(mutex);
    auto &s = *session;
    if (!s.advance(Step::Pass, Step::Viewport, cb, contents == VK_SUBPASS_CONTENTS_INLINE &&
                   info->renderPass == s.pass && entire(info->renderArea) && info->clearValueCount == 2 &&
                   info->pClearValues[1].depthStencil.depth == 1.f, __func__)) return;
    std::memcpy(s.data.clear, info->pClearValues->color.float32, sizeof s.data.clear);
    for (float c : s.data.clear) s.check(std::isfinite(c), __func__);
}

void CmdSetViewport(VkCommandBuffer cb, uint32_t first, uint32_t n, const VkViewport *v) {
    nextCmdSetViewport(cb, first, n, v);
    Lock lock(mutex);
    auto &s = *session;
    s.advance(Step::Viewport, Step::Scissor, cb, !first && n == 1 && v->x == 0.f && v->y == 0.f &&
              v->width == s.data.width && v->height == s.data.height &&
              v->minDepth == 0.f && v->maxDepth == 1.f, __func__);
}

void CmdSetScissor(VkCommandBuffer cb, uint32_t first, uint32_t n, const VkRect2D *rects) {
    nextCmdSetScissor(cb, first, n, rects);
    Lock lock(mutex);
    session->advance(Step::Scissor, Step::Descriptor, cb, !first && n == 1 && entire(*rects), __func__);
}

void CmdBindDescriptorSets(VkCommandBuffer cb, VkPipelineBindPoint point, VkPipelineLayout layout,
                           uint32_t first, uint32_t n, const VkDescriptorSet *sets,
                           uint32_t dynamicCount, const uint32_t *offsets) {
    nextCmdBindDescriptorSets(cb, point, layout, first, n, sets, dynamicCount, offsets);
    Lock lock(mutex);
    auto &s = *session;
    if (s.advance(Step::Descriptor, Step::Pipeline, cb, point == VK_PIPELINE_BIND_POINT_GRAPHICS &&
                  layout == s.layout && !first && n == 1 && !dynamicCount &&
                  (sets[0] == s.descriptors[0] || sets[0] == s.descriptors[1]), __func__))
        s.selected = sets[0] == s.descriptors[0] ? 4 : 5;
}

void CmdBindPipeline(VkCommandBuffer cb, VkPipelineBindPoint point, VkPipeline pipeline) {
    nextCmdBindPipeline(cb, point, pipeline);
    Lock lock(mutex);
    session->advance(Step::Pipeline, Step::Vertex, cb,
                     point == VK_PIPELINE_BIND_POINT_GRAPHICS && pipeline == session->pipeline, __func__);
}

void CmdBindVertexBuffers(VkCommandBuffer cb, uint32_t first, uint32_t n, const VkBuffer *buffers,
                          const VkDeviceSize *offsets) {
    nextCmdBindVertexBuffers(cb, first, n, buffers, offsets);
    Lock lock(mutex);
    session->advance(Step::Vertex, Step::Index, cb, !first && n == 1 &&
                     buffers[0] == session->buffers[1].handle && !offsets[0], __func__);
}

void CmdBindIndexBuffer(VkCommandBuffer cb, VkBuffer b, VkDeviceSize off, VkIndexType type) {
    nextCmdBindIndexBuffer(cb, b, off, type);
    Lock lock(mutex);
    session->advance(Step::Index, Step::Draw, cb, type == VK_INDEX_TYPE_UINT32 && !off &&
                     b == session->buffers[3].handle, __func__);
}

void CmdDrawIndexed(VkCommandBuffer cb, uint32_t n, uint32_t instances, uint32_t first,
                    int32_t vertex, uint32_t firstInstance) {
    {
        Lock lock(mutex);
        auto &s = *session;
        if (s.advance(Step::Draw, Step::EndPass, cb, (n == 0 || n == 3) && instances == 1 && !first &&
                      !vertex && !firstInstance, __func__)) {
            for (uint32_t i : s.data.indices) s.check(i < 3, __func__);
            // Regression control: submit and serialize the same empty draw.
            const char *drop = std::getenv("MTK_TRIANGLE_DROP_DRAW");
            if (s.active() && drop && !std::strcmp(drop, "1")) n = 0;
            s.data.count = n;
        }
    }
    nextCmdDrawIndexed(cb, n, instances, first, vertex, firstInstance);
}

void CmdDraw(VkCommandBuffer cb, uint32_t n, uint32_t instances, uint32_t vertex, uint32_t first) {
    nextCmdDraw(cb, n, instances, vertex, first);
    Lock lock(mutex);
    session->check(false, __func__);
}

void CmdEndRenderPass(VkCommandBuffer cb) {
    nextCmdEndRenderPass(cb);
    Lock lock(mutex);
    session->advance(Step::EndPass, Step::End, cb, true, __func__);
}

VkResult EndCommandBuffer(VkCommandBuffer cb) {
    auto r = nextEndCommandBuffer(cb);
    Lock lock(mutex);
    bool upload = session->step == Step::EndUpload;
    session->advance(upload ? Step::EndUpload : Step::End,
                     upload ? Step::SubmitUpload : Step::Submit, cb, r == VK_SUCCESS, __func__);
    return r;
}

VkResult QueueSubmit(VkQueue queue, uint32_t n, const VkSubmitInfo *p, VkFence fence) {
    auto &s = *session;
    {
        Lock lock(mutex);
        if (s.check(n == 1 && p->commandBufferCount == 1 &&
                    *p->pCommandBuffers == s.command, __func__)) {
            if (s.step == Step::SubmitUpload) {
                s.advance(Step::SubmitUpload, Step::Acquire, s.command,
                          !p->waitSemaphoreCount && !p->signalSemaphoreCount, __func__);
            } else if (s.advance(Step::Submit, Step::Present, s.command,
                       p->waitSemaphoreCount == 1 && *p->pWaitSemaphores == s.available &&
                       p->signalSemaphoreCount == 1 && s.buffers[s.selected].mapped, __func__)) {
                // Only copy the descriptor-bound UBO, at submission time.
                std::memcpy(s.data.uniforms, s.buffers[s.selected].mapped, sizeof s.data.uniforms);
                s.finished = *p->pSignalSemaphores;
            }
        }
    }
    auto r = nextQueueSubmit(queue, n, p, fence);
    Lock lock(mutex);
    s.check(r == VK_SUCCESS, __func__);
    return r;
}

VkResult QueuePresentKHR(VkQueue queue, const VkPresentInfoKHR *info) {
    auto r = nextQueuePresentKHR(queue, info);
    Lock lock(mutex);
    auto &s = *session;
    if (s.check(s.step == Step::Present && (r == VK_SUCCESS || r == VK_SUBOPTIMAL_KHR) &&
                info->waitSemaphoreCount == 1 && *info->pWaitSemaphores == s.finished &&
                info->swapchainCount == 1 && *info->pSwapchains == s.swapchain &&
                *info->pImageIndices == s.image, __func__)) {
        s.step = Step::Done;
        s.save();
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
