// Validate DGC token reconstruction without submitting any Vulkan work.
#include "../native/stream.hpp"
#include "../native/dgc_vertex.hpp"
#include <cassert>

static void splitVertexDraw(Stream &stream, VkIndirectCommandsLayoutCreateInfoEXT info) {
    DgcVertex dgc;
    auto layout = reinterpret_cast<VkIndirectCommandsLayoutEXT>(1);
    auto indirect = reinterpret_cast<VkBuffer>(2);
    auto vertex = reinterpret_cast<VkBuffer>(3);
    auto alias = reinterpret_cast<VkBuffer>(4);
    auto memory = reinterpret_cast<VkDeviceMemory>(5);
    VkBufferCreateInfo ci{};
    ci.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO;
    ci.usage = VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT;
    ci.size = 31;
    dgc.created(indirect, ci);
    ci.size = 32;
    ci.usage |= VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;
    dgc.created(indirect, ci);
    assert(dgc.buffers.empty());
    ci.usage &= ~VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;
    dgc.created(indirect, ci);
    dgc.queried(indirect, 0x1000);
    assert(!dgc.split(layout, info)); // no sparse vertex buffer
    ci.size = 64;
    ci.flags = VK_BUFFER_CREATE_SPARSE_BINDING_BIT;
    ci.usage = VK_BUFFER_USAGE_VERTEX_BUFFER_BIT | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT;
    dgc.created(vertex, ci);
    dgc.queried(vertex, 0x2000);
    auto tokens = info.pTokens;
    assert(dgc.split(layout, info));
    assert(info.tokenCount == 1 && info.pTokens == tokens + 1);
    assert(info.indirectStride == 32 && info.pTokens->offset == 16);
    stream.recoverToken(&info); // the split layout must still be replayable

    struct Block {
        DgcVertex::Vertex bind;
        VkDrawIndirectCommand draw;
    } block{{0x2000, 64, 16}, {4, 1, 0, 0}};
    static_assert(sizeof(Block) == DgcVertex::stride);
    struct Mapping {
        const unsigned char *address;
        VkDeviceSize offset;
        std::vector<unsigned char> snapshot;
    };
    std::unordered_map<VkDeviceMemory, Mapping> maps;
    maps[memory] = {reinterpret_cast<const unsigned char *>(&block), 0,
                    std::vector<unsigned char>(sizeof(block))};
    VkGeneratedCommandsInfoEXT cmd{};
    cmd.sType = VK_STRUCTURE_TYPE_GENERATED_COMMANDS_INFO_EXT;
    cmd.shaderStages = info.shaderStages;
    cmd.indirectCommandsLayout = layout;
    cmd.indirectAddress = 0x1000;
    cmd.indirectAddressSize = sizeof(block);
    cmd.maxSequenceCount = 1;
    DgcVertex::Binding out{};
    auto resolve = [&] { return dgc.resolve(cmd, maps, out); };
    dgc.bound(indirect, memory, 8);
    assert(!resolve());
    dgc.bound(indirect, memory, 0);
    cmd.maxSequenceCount = 2;
    assert(!resolve());
    cmd.maxSequenceCount = 1;
    block.bind.bufferAddress = 0x2010;
    assert(!resolve());
    block.bind.bufferAddress = 0x2000;
    block.bind.size = 65;
    assert(!resolve());
    block.bind.size = 64;
    dgc.created(alias, ci);
    dgc.queried(alias, 0x2000);
    assert(!resolve());
    dgc.buffers.erase(alias);
    assert(resolve() && out.unit == 15 && out.buffer == vertex);
    assert(!out.offset && out.size == 64 && out.stride == 16);
    block.draw.vertexCount = 3;
    assert(dgc.unchanged(maps) && resolve());
    block.bind.stride = 8;
    assert(!dgc.unchanged(maps) && !resolve());
    block.bind.stride = 16;
    maps.clear();
    assert(!dgc.unchanged(maps));
}

int main() {
    Stream stream(__FILE__, "/dev/null");
    auto layout = reinterpret_cast<VkPipelineLayout>(1);
    auto pipeline = reinterpret_cast<VkPipeline>(2);
    auto other = reinterpret_cast<VkPipeline>(3);
    constexpr auto token = VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_TOKEN_EXT;
    constexpr uint32_t drawOffset = sizeof(VkBindVertexBufferIndirectCommandEXT);
    VkIndirectCommandsLayoutTokenEXT tokens[] = {
        {token, nullptr, VK_INDIRECT_COMMANDS_TOKEN_TYPE_VERTEX_BUFFER_EXT, {}, 0},
        {token, nullptr, VK_INDIRECT_COMMANDS_TOKEN_TYPE_DRAW_EXT, {}, drawOffset},
    };
    VkIndirectCommandsLayoutCreateInfoEXT info{
        VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_CREATE_INFO_EXT, nullptr, 0,
        VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT,
        drawOffset + sizeof(VkDrawIndirectCommand), layout, 2, tokens};
    auto reject = [&] {
        try {
            stream.recoverToken(&info);
            assert(false);
        } catch (const std::runtime_error &) {
        }
    };

    // An explicit token needs no pipeline history. A missing one cannot default to zero.
    VkIndirectCommandsVertexBufferTokenEXT supplied{15};
    tokens[0].data.pVertexBuffer = &supplied;
    stream.recoverToken(&info);
    assert(tokens[0].data.pVertexBuffer->vertexBindingUnit == 15);
    splitVertexDraw(stream, info);
    supplied.vertexBindingUnit = 16;
    reject();
    tokens[0].data.pVertexBuffer = nullptr;
    reject();

    VkVertexInputBindingDescription bindings[] = {
        {3, 16, VK_VERTEX_INPUT_RATE_VERTEX}, {4, 16, VK_VERTEX_INPUT_RATE_VERTEX}};
    VkVertexInputAttributeDescription attr{0, 3, VK_FORMAT_R32G32B32A32_SFLOAT, 0};
    VkPipelineVertexInputStateCreateInfo input{
        VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO, nullptr, 0, 1, bindings, 1, &attr};
    VkDynamicState state = VK_DYNAMIC_STATE_VERTEX_INPUT_BINDING_STRIDE_EXT;
    VkPipelineDynamicStateCreateInfo dynamic{
        VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO, nullptr, 0, 1, &state};
    VkGraphicsPipelineCreateInfo graphics{};
    graphics.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;
    graphics.layout = layout;
    graphics.pVertexInputState = &input;
    graphics.pDynamicState = &dynamic;
    stream.saveVertexBinding(pipeline, graphics);
    input.pVertexBindingDescriptions = &bindings[1];
    attr.binding = 4;
    stream.saveVertexBinding(other, graphics);
    reject(); // two live pipelines disagree
    graphics.layout = reinterpret_cast<VkPipelineLayout>(4);
    stream.saveVertexBinding(other, graphics);
    stream.recoverToken(&info);
    assert(tokens[0].data.pVertexBuffer->vertexBindingUnit == 3);
    graphics.layout = layout;
    tokens[0].data.pVertexBuffer = nullptr;
    tokens[1].offset = 0;
    reject();
    tokens[1].offset = drawOffset;
    --info.indirectStride;
    reject();
    ++info.indirectStride;
    stream.vertexBindings.erase(pipeline);
    reject(); // only the unrelated pipeline remains

    input.pVertexBindingDescriptions = bindings;
    input.vertexBindingDescriptionCount = 2;
    stream.saveVertexBinding(pipeline, graphics);
    reject();
    input.vertexBindingDescriptionCount = 1;
    stream.saveVertexBinding(pipeline, graphics);
    reject(); // attribute still references binding 4
    attr.binding = 3;
    state = VK_DYNAMIC_STATE_VERTEX_INPUT_EXT;
    stream.saveVertexBinding(pipeline, graphics);
    reject();
    state = VK_DYNAMIC_STATE_VERTEX_INPUT_BINDING_STRIDE_EXT;
    stream.saveVertexBinding(pipeline, graphics);
    stream.forgetLayout(layout);
    assert(stream.vertexBindings.count(other) == 1);
    reject(); // reusing the layout handle cannot revive a stale binding

    VkPushConstantRange range{VK_SHADER_STAGE_COMPUTE_BIT, 8, sizeof(uint32_t)};
    VkPipelineLayoutCreateInfo ci{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, nullptr,
                                  0, 0, nullptr, 1, &range};
    stream.saveRange(layout, &ci);
    tokens[0] = {token, nullptr, VK_INDIRECT_COMMANDS_TOKEN_TYPE_PUSH_CONSTANT_EXT, {}, 0};
    tokens[1] = {token, nullptr, VK_INDIRECT_COMMANDS_TOKEN_TYPE_DISPATCH_EXT, {}, range.size};
    info.shaderStages = VK_SHADER_STAGE_COMPUTE_BIT;
    info.indirectStride = range.size + sizeof(VkDispatchIndirectCommand);
    stream.recoverToken(&info);
    assert(tokens[0].data.pPushConstant->updateRange.offset == range.offset);
}
