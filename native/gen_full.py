"""Generate the Vulkan entry points used by the one-frame headless suite.

The XML supplies field order and array lengths. Wire pointer conventions,
special records and extension structures are specific to Carbon 0.17.
"""

import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1])
opcodes = json.loads(Path(__file__).with_name("opcodes.json").read_text())
types = {t.get("name", t.findtext("name")): t for t in root.findall("types/type")}
commands = {c.get("name", c.findtext("proto/name")): c for c in root.findall("commands/command")}

# Only types used as extra pNext nodes in these fixtures.
extensions = """
VkBufferUsageFlags2CreateInfo VkGeneratedCommandsPipelineInfoEXT
VkPipelineRasterizationLineStateCreateInfo VkImageViewMinLodCreateInfoEXT
VkDeviceGroupDeviceCreateInfo VkDeviceGroupSubmitInfo VkDeviceGroupCommandBufferBeginInfo VkDeviceGroupRenderPassBeginInfo
VkShaderModuleCreateInfo VkRenderingInputAttachmentIndexInfo
VkPipelineShaderStageRequiredSubgroupSizeCreateInfo
VkPhysicalDeviceScalarBlockLayoutFeatures VkMemoryDedicatedAllocateInfo
VkFramebufferAttachmentsCreateInfo VkRenderPassAttachmentBeginInfo
VkPhysicalDeviceShaderSubgroupExtendedTypesFeatures VkPhysicalDeviceShaderAtomicInt64Features
VkPhysicalDeviceShaderFloat16Int8Features
VkPhysicalDevice8BitStorageFeatures VkPhysicalDevice16BitStorageFeatures

VkPhysicalDeviceFeatures2 VkPhysicalDeviceDynamicRenderingFeatures
VkPhysicalDeviceDynamicRenderingLocalReadFeatures VkPhysicalDeviceSynchronization2Features
VkPhysicalDeviceMeshShaderFeaturesEXT VkPhysicalDeviceMultiviewFeatures
VkPhysicalDeviceVulkan12Features VkPhysicalDeviceVulkan13Features VkPhysicalDeviceTimelineSemaphoreFeatures
VkPhysicalDeviceDescriptorIndexingFeatures VkPhysicalDeviceBufferDeviceAddressFeatures
VkPhysicalDeviceExtendedDynamicStateFeaturesEXT VkPhysicalDeviceExtendedDynamicState2FeaturesEXT
VkPhysicalDeviceExtendedDynamicState3FeaturesEXT VkPhysicalDeviceShaderObjectFeaturesEXT
VkPhysicalDeviceInlineUniformBlockFeatures VkPhysicalDeviceGraphicsPipelineLibraryFeaturesEXT
VkPhysicalDeviceRayTracingPipelineFeaturesKHR VkPhysicalDeviceRayQueryFeaturesKHR
VkPhysicalDeviceRayTracingPositionFetchFeaturesKHR VkPhysicalDeviceAccelerationStructureFeaturesKHR
VkPipelineLibraryCreateInfoKHR VkGraphicsPipelineLibraryCreateInfoEXT
VkCommandBufferInheritanceRenderingInfo VkPipelineRenderingCreateInfo
VkDescriptorPoolInlineUniformBlockCreateInfo VkDescriptorSetLayoutBindingFlagsCreateInfo
VkDescriptorSetVariableDescriptorCountAllocateInfo VkWriteDescriptorSetInlineUniformBlock
VkWriteDescriptorSetAccelerationStructureKHR VkRenderPassMultiviewCreateInfo
VkSemaphoreTypeCreateInfo VkTimelineSemaphoreSubmitInfo VkMemoryAllocateFlagsInfo
VkPhysicalDeviceMultiviewProperties VkPhysicalDevicePushDescriptorProperties
VkPhysicalDeviceRayTracingPipelinePropertiesKHR VkFormatProperties3
VkPhysicalDeviceVulkan11Features
VkPhysicalDeviceVulkan14Features
VkPhysicalDevice4444FormatsFeaturesEXT
VkPhysicalDeviceAttachmentFeedbackLoopDynamicStateFeaturesEXT
VkPhysicalDeviceAttachmentFeedbackLoopLayoutFeaturesEXT
VkPhysicalDeviceBorderColorSwizzleFeaturesEXT
VkPhysicalDeviceColorWriteEnableFeaturesEXT
VkPhysicalDeviceComputeShaderDerivativesFeaturesKHR
VkPhysicalDeviceConditionalRenderingFeaturesEXT
VkPhysicalDeviceCustomBorderColorFeaturesEXT
VkPhysicalDeviceDepthClipControlFeaturesEXT
VkPhysicalDeviceDepthClipEnableFeaturesEXT
VkPhysicalDeviceDescriptorBufferFeaturesEXT
VkPhysicalDeviceDeviceGeneratedCommandsFeaturesEXT
VkPhysicalDeviceDynamicRenderingUnusedAttachmentsFeaturesEXT
VkPhysicalDeviceImage2DViewOf3DFeaturesEXT
VkPhysicalDeviceImageSlicedViewOf3DFeaturesEXT
VkPhysicalDeviceLegacyVertexAttributesFeaturesEXT
VkPhysicalDeviceMaintenance7FeaturesKHR
VkPhysicalDeviceMaintenance8FeaturesKHR
VkPhysicalDeviceMemoryPriorityFeaturesEXT
VkPhysicalDeviceMultiDrawFeaturesEXT
VkPhysicalDeviceMultisampledRenderToSingleSampledFeaturesEXT
VkPhysicalDeviceMutableDescriptorTypeFeaturesEXT
VkPhysicalDeviceNestedCommandBufferFeaturesEXT
VkPhysicalDeviceNonSeamlessCubeMapFeaturesEXT
VkPhysicalDevicePageableDeviceLocalMemoryFeaturesEXT
VkPhysicalDevicePipelineLibraryGroupHandlesFeaturesEXT
VkPhysicalDevicePrimitiveTopologyListRestartFeaturesEXT
VkPhysicalDevicePrimitivesGeneratedQueryFeaturesEXT
VkPhysicalDeviceProvokingVertexFeaturesEXT
VkPhysicalDeviceRasterizationOrderAttachmentAccessFeaturesEXT
VkPhysicalDeviceRayTracingMaintenance1FeaturesKHR
VkPhysicalDeviceRobustness2FeaturesEXT
VkPhysicalDeviceShaderAtomicFloat2FeaturesEXT
VkPhysicalDeviceShaderAtomicFloatFeaturesEXT
VkPhysicalDeviceShaderClockFeaturesKHR
VkPhysicalDeviceShaderMaximalReconvergenceFeaturesKHR
VkPhysicalDeviceShaderRelaxedExtendedInstructionFeaturesKHR
VkPhysicalDeviceShaderReplicatedCompositesFeaturesEXT
VkPhysicalDeviceSwapchainMaintenance1FeaturesEXT
VkPhysicalDeviceTexelBufferAlignmentFeaturesEXT
VkPhysicalDeviceTransformFeedbackFeaturesEXT
VkPhysicalDeviceVertexInputDynamicStateFeaturesEXT
VkPhysicalDeviceYcbcr2Plane444FormatsFeaturesEXT
VkPhysicalDeviceYcbcrImageArraysFeaturesEXT
VkPipelineCreateFlags2CreateInfo
""".split()


def decl(m):
    if m.tag == "param" and m.findtext("name") == "blendConstants":
        return "const float *blendConstants"
    return (m.text or "") + m.findtext("type") + (m.find("type").tail or "") + m.findtext("name")


def fields(t):
    return [
        m for m in t if m.tag in ("member", "param") and "vulkan" in m.get("api", "vulkan").split(",")
    ]


def kind(t):
    return types[t].get("category") if t in types else ""


def canonical(table, n):
    while table[n].get("alias"):
        n = table[n].get("alias")
    return n


def skip_record(name):
    return (
        (
            name.startswith("vkGet")
            and name
            not in {
                "vkGetDeviceQueue",
                "vkGetSwapchainImagesKHR",
                "vkGetBufferDeviceAddress",
                "vkGetBufferDeviceAddressKHR",
                "vkGetAccelerationStructureDeviceAddressKHR",
                "vkGetRayTracingShaderGroupHandlesKHR",
            }
        )
        or "DebugUtils" in name
        or name == "vkEnumerateDeviceExtensionProperties"
    )


def shapes(names):
    todo = list(extensions)
    for n in names:
        todo.extend(m.findtext("type") for m in fields(commands[canonical(commands, n)]))
    seen = set()
    while todo:
        t = todo.pop()
        if t not in types:
            continue
        t = canonical(types, t)
        if t in seen or t == "VkAllocationCallbacks" or kind(t) not in ("struct", "union"):
            continue
        if kind(t) == "struct":
            seen.add(t)
        if kind(t) == "struct" or t == "VkAccelerationStructureGeometryDataKHR":
            todo.extend(m.findtext("type") for m in fields(types[t]))
    return sorted(seen)


def length(m, prefix=""):
    n = m.findtext("name")
    size = m.get("len")
    # VkWriteDescriptorSet may have non-null pointers in ignored fields.
    # Carbon records those pointer tokens with zero elements. Never follow
    # the ignored arrays when reading application memory.
    if size == "descriptorCount" and n in ("pImageInfo", "pBufferInfo", "pTexelBufferView"):
        kind = prefix + "descriptorType"
        if n == "pImageInfo":
            used = f"{kind}<=VK_DESCRIPTOR_TYPE_STORAGE_IMAGE || {kind}==VK_DESCRIPTOR_TYPE_INPUT_ATTACHMENT"
        elif n == "pBufferInfo":
            used = f"{kind}>=VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER && {kind}<=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER_DYNAMIC"
        else:
            used = f"{kind}==VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER || {kind}==VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER"
        return f"(({used}) ? {prefix}descriptorCount : 0)"
    if n == "pCode" and m.findtext("type") == "uint32_t":
        return prefix + "codeSize/4"
    if n == "pSampleMask":
        return "1"
    if n == "ppBuildRangeInfos":
        return "infoCount"
    if not size or size == "null-terminated":
        return None
    if (
        size.startswith("p")
        and not "->" in size
        and size not in ("poolSizeCount", "pipelineCount", "physicalDeviceCount")
    ):
        if size in (
            "pSwapchainImageCount",
            "pDataSize",
            "pPhysicalDeviceCount",
            "pQueueFamilyPropertyCount",
            "pPropertyCount",
            "pSurfaceFormatCount",
            "pPresentModeCount",
            "pSparseMemoryRequirementCount",
        ):
            return "*" + size
    return prefix + size.split(",")[0]


def special(m):
    t = m.findtext("type")
    if t == "VkDeviceOrHostAddressConstKHR" or t == "VkDeviceOrHostAddressKHR":
        return ".deviceAddress"
    return ""


def write_member(m, prefix="", out=False):
    n, t = m.findtext("name"), m.findtext("type")
    v = prefix + n
    if n == "lineStipplePattern":  # uint16_t occupying a four-byte wire slot
        return f"e.put(uint32_t({v}));"
    d = decl(m)
    if t == "VkIndirectCommandsTokenDataEXT":
        # The vendor reader consumes the active union member for PUSH_CONSTANT
        # and no payload for DISPATCH. Do not serialize the host pointer itself.
        return """if (a.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_PUSH_CONSTANT_EXT && a.data.pPushConstant) {
    token(e,a.data.pPushConstant);
    pack(e,a.data.pPushConstant->updateRange);
  } else if (a.type != VK_INDIRECT_COMMANDS_TOKEN_TYPE_DISPATCH_EXT) {
    e.fail("unsupported indirect commands token");
  }"""
    if n == "pNext":
        return f"chain(e,{v});"
    if m.tag == "param" and n == "blendConstants":
        # vkCmdSetBlendConstants is a decayed array parameter. Unlike the
        # array inside VkPipelineColorBlendStateCreateInfo, it has no count.
        return "token(e,blendConstants); if(blendConstants) e.bytes(blendConstants,4*sizeof(float));"
    if t == "VkAllocationCallbacks":
        return f'if ({v}) {{e.fail("allocator");}} e.put(uint64_t(0));'
    if t == "VkAccelerationStructureGeometryDataKHR":
        return "geometry(e,a);"
    if "*" not in d:
        if "[" in (m.find("name").tail or ""):
            return f"fixed(e,{v});"
        return f"pack(e,{v}{special(m)});"
    if t == "char" and d.count("*") == 1:
        return f"string_value(e,{v});"
    if n == "pShaderGroupCaptureReplayHandle":
        return f'if ({v}) {{e.fail("shaderGroupCaptureReplayHandle");}} e.put(uint64_t(0));'
    if n == "ppBuildRangeInfos":
        return "ranges(e,infoCount,pInfos,ppBuildRangeInfos);"
    size = length(m, prefix)
    if n == "ppGeometries":
        return f'if ({v}) {{e.fail("ppGeometries");}} e.put(uint64_t(0));'
    if n == "ppData":
        return "if (ppData) e.put(uint64_t(*ppData));"
    if n == "pCode" and t == "void":
        return f"blob(e,{v},{size});"
    if t == "void":
        assert size, (v, d)
        return f"blob(e,{v},{size},{str(out).lower()});"
    if d.count("*") == 2:
        assert t == "char", (n, d)
        return f"strings(e,{v},{size});"
    return f"pointer(e,{v},{size or '-1'},{str(out).lower()});"


def forwards(names):
    for n in names:
        c = commands[canonical(commands, n)]
        ps = fields(c)
        params = ", ".join(decl(m) for m in ps)
        args = ", ".join(m.findtext("name") for m in ps)
        ret = c.findtext("proto/type")
        print(f"static VKAPI_ATTR {ret} VKAPI_CALL hook_{n}({params}) {{")
        print(f'  {"auto result = " if ret != "void" else ""}forward_vk<PFN_{n}>("{n}",{args});')
        print("  Event e;")
        if n == "vkAllocateCommandBuffers":
            print("""
  if (result == VK_SUCCESS && pAllocateInfo->level == VK_COMMAND_BUFFER_LEVEL_PRIMARY) {
    auto &primary = full_layer::recorder().primaries;
    for (uint32_t i = 0; i < pAllocateInfo->commandBufferCount; ++i)
      primary[pCommandBuffers[i]] = {device, pAllocateInfo->commandPool};
  }""")
        elif n == "vkBeginCommandBuffer":
            # Vulkan ignores pInheritanceInfo for primary buffers even with
            # RENDER_PASS_CONTINUE_BIT. Do not read the ignored pointer.
            print("""
  VkCommandBufferBeginInfo primary{};
  if (pBeginInfo && full_layer::recorder().primaries.count(commandBuffer)) {
    primary = {pBeginInfo->sType, pBeginInfo->pNext, pBeginInfo->flags, nullptr};
    pBeginInfo = &primary;
  }""")
        print(f"  e.put(uint32_t({opcodes[n]:#x}));")
        outputs = []
        for m in ps:
            if n == "vkCmdPushDescriptorSetWithTemplate" and m.findtext("name") == "pData":
                print("  pack_push(e,descriptorUpdateTemplate,layout,set,pData);")
            elif "*" in decl(m) and "const" not in decl(m):
                print("  token(e," + m.findtext("name") + ");")
                outputs.append(m)
            else:
                print("  " + write_member(m))
        if ret != "void":
            print("  e.put(result);")
        for m in outputs:
            print("  " + write_member(m, out=True))
        if n == "vkCreateInstance":
            # full.write expands the first compact instance declaration. For
            # later instances emit the complete device manifest in place.
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from writer import physical_device

            body = ",".join(map(str, physical_device()[28:]))
            print(
                """
  if (result == VK_SUCCESS) {
    static bool first = true; // protected by Event's recorder lock
    e.put(uint32_t(0x04020000));
    e.put(*pInstance);
    if (!first) e.put(uint64_t(1));
    e.put(full_physical(*pInstance));
    if (!first) {
      static const unsigned char capabilities[] = {"""
                + body
                + """};
      e.bytes(capabilities, sizeof capabilities);
    }
    first = false;
  }"""
            )
        elif n in (
            "vkAllocateMemory",
            "vkCreateBuffer",
            "vkCreateAccelerationStructureKHR",
            "vkCreateRayTracingPipelinesKHR",
        ):
            print("  e.put(uint64_t(0));")
        if n in ("vkCreateImage", "vkCreateBuffer"):
            b = n[8:]
            index = 1 if b == "Image" else 2
            print(
                f"  if(result==VK_SUCCESS) requirements(e,{index},device,*p{b},full_{b.lower()}_requirements(device,*p{b}));"
            )
        elif n == "vkCreateDescriptorUpdateTemplate":
            print("""
  if (result == VK_SUCCESS) {
    if (!PushTemplates::supported(pCreateInfo)) e.fail("unsupported descriptor template");
    else pushTemplates.layouts[*pDescriptorUpdateTemplate] = pCreateInfo->pipelineLayout;
  }""")
        elif n == "vkDestroyDescriptorUpdateTemplate":
            print("  pushTemplates.layouts.erase(descriptorUpdateTemplate);")
        elif n == "vkCreateSwapchainKHR":
            print(
                "  e.put(uint32_t(result == VK_SUCCESS ? full_swapchain_count(device,*pSwapchain) : 0));"
            )
        if ret != "void":
            print("  return result;")
        print("}")


def writer():
    names = [n for n in opcodes if not skip_record(n)]
    structures = shapes(names)
    print('#include "full_layer.hpp"')
    for t in structures:
        print(f"static void pack(Event&, const {t}&);")
    print('#include "pack.hpp"')
    for t in structures:
        print(f"static void pack(Event& e, const {t}& a) {{")
        for m in fields(types[t]):
            print("  " + write_member(m, "a."))
        print("}")
    print("static bool pack_chain(Event& e, const VkBaseInStructure* p) { switch(p->sType) {")
    for t in extensions:
        tag = fields(types[t])[0].get("values")
        print(f"  case {tag}: pack(e,*reinterpret_cast<const {t}*>(p)); return true;")
    print("  default: return false; } }")
    forwards(names)
    print("static PFN_vkVoidFunction generated(const char *name) {")
    for n in names:
        print(f'  if (!strcmp(name,"{n}")) return reinterpret_cast<PFN_vkVoidFunction>(hook_{n});')
    print("  return nullptr; }")
    for group in ("device", "instance"):
        print(f"static const char *const *full_{group}_commands() {{ static const char* list[]={{")
        for n in names:
            if n in ("vkCreateDevice", "vkCreateInstance"):
                continue
            instance = fields(commands[canonical(commands, n)])[0].findtext("type") in (
                "VkInstance",
                "VkPhysicalDevice",
            )
            if instance == (group == "instance"):
                print(f'  "{n}",')
        print("  nullptr}; return list; }")


if __name__ == "__main__":
    writer()
