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
VkExternalMemoryBufferCreateInfo VkExportMemoryAllocateInfo VkImportMemoryFdInfoKHR
VkFramebufferAttachmentsCreateInfo VkRenderPassAttachmentBeginInfo
VkAttachmentDescriptionStencilLayout VkAttachmentReferenceStencilLayout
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
VkMutableDescriptorTypeCreateInfoEXT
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
VkPhysicalDeviceBlendOperationAdvancedFeaturesEXT
VkPhysicalDeviceBorderColorSwizzleFeaturesEXT
VkPhysicalDeviceColorWriteEnableFeaturesEXT
VkPhysicalDeviceComputeShaderDerivativesFeaturesKHR
VkPhysicalDeviceConditionalRenderingFeaturesEXT
VkPhysicalDeviceCooperativeMatrix2FeaturesNV
VkPhysicalDeviceCooperativeMatrixFeaturesKHR
VkPhysicalDeviceCustomBorderColorFeaturesEXT
VkPhysicalDeviceDepthBiasControlFeaturesEXT
VkPhysicalDeviceDepthClipControlFeaturesEXT
VkPhysicalDeviceDepthClipEnableFeaturesEXT
VkPhysicalDeviceDescriptorBufferFeaturesEXT
VkPhysicalDeviceDeviceGeneratedCommandsFeaturesEXT
VkPhysicalDeviceDynamicRenderingUnusedAttachmentsFeaturesEXT
VkPhysicalDeviceFragmentShaderInterlockFeaturesEXT
VkPhysicalDeviceImage2DViewOf3DFeaturesEXT
VkPhysicalDeviceImageSlicedViewOf3DFeaturesEXT
VkPhysicalDeviceImageViewMinLodFeaturesEXT
VkPhysicalDeviceLegacyVertexAttributesFeaturesEXT
VkPhysicalDeviceMaintenance4Features
VkPhysicalDeviceMaintenance5Features
VkPhysicalDeviceMaintenance6Features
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
VkPhysicalDeviceShaderImageAtomicInt64FeaturesEXT
VkPhysicalDeviceShaderMaximalReconvergenceFeaturesKHR
VkPhysicalDeviceShaderQuadControlFeaturesKHR
VkPhysicalDeviceShaderRelaxedExtendedInstructionFeaturesKHR
VkPhysicalDeviceShaderReplicatedCompositesFeaturesEXT
VkPhysicalDeviceSwapchainMaintenance1FeaturesEXT
VkPhysicalDeviceTexelBufferAlignmentFeaturesEXT
VkPhysicalDeviceTransformFeedbackFeaturesEXT
VkPhysicalDeviceVertexInputDynamicStateFeaturesEXT
VkPhysicalDeviceWorkgroupMemoryExplicitLayoutFeaturesKHR
VkPhysicalDeviceSamplerYcbcrConversionFeatures VkSamplerYcbcrConversionInfo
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


def descriptor_members():
    """Only the member selected by VkDescriptorGetInfoEXT::type is valid."""
    for m in fields(types["VkDescriptorDataEXT"]):
        for selector in m.get("selection").split(","):
            yield selector, m.findtext("name")


def canonical(table, n):
    while table[n].get("alias"):
        n = table[n].get("alias")
    return n


# dEQP enables these features on newer lavapipe. Keep older registries
# buildable, and resolve promoted EXT aliases before reading their members.
new_features = """
VkPhysicalDeviceCopyMemoryIndirectFeaturesKHR
VkPhysicalDeviceMaintenance9FeaturesKHR
VkPhysicalDeviceMaintenance10FeaturesKHR
VkPhysicalDeviceShaderUntypedPointersFeaturesKHR
VkPhysicalDeviceUnifiedImageLayoutsFeaturesKHR
VkPhysicalDeviceZeroInitializeDeviceMemoryFeaturesEXT
""".split()
# PVRCarbon 2026 R2 writes just the original sType after a nested
# placeholder for these features. Keep normal MTK recordings lossless.
carbon_omitted_features = {
    "VkPhysicalDeviceDescriptorHeapFeaturesEXT": 1000135009,
    "VkPhysicalDeviceDeviceAddressCommandsFeaturesKHR": 1000318006,
    "VkPhysicalDeviceMaintenance11FeaturesKHR": 1000657000,
    "VkPhysicalDeviceMultisampledRenderToSwapchainFeaturesEXT": 1000616000,
    "VkPhysicalDevicePrimitiveRestartIndexFeaturesEXT": 1000678000,
}
extensions.extend(t for t in (*new_features, *carbon_omitted_features) if t in types)
extensions = [canonical(types, t) for t in extensions]


def skip_record(name):
    return (
        (
            name.startswith("vkGet")
            and name
            not in {
                "vkGetDeviceQueue",
                "vkGetDescriptorEXT",
                "vkGetDescriptorSetLayoutBindingOffsetEXT",
                "vkGetDescriptorSetLayoutSizeEXT",
                "vkGetMemoryFdKHR",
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


# Device extensions with output structures verified on 0.17. The registry
# supplies their sTypes, promotions, aliases and valid pNext parents.
manifest_extensions = set("""
VK_AMDX_shader_enqueue VK_ARM_rasterization_order_attachment_access VK_EXT_4444_formats
VK_EXT_attachment_feedback_loop_dynamic_state VK_EXT_attachment_feedback_loop_layout
VK_EXT_border_color_swizzle VK_EXT_color_write_enable VK_EXT_conditional_rendering
VK_EXT_custom_border_color VK_EXT_depth_clip_control VK_EXT_depth_clip_enable
VK_EXT_descriptor_buffer VK_EXT_descriptor_indexing VK_EXT_device_generated_commands
VK_EXT_dynamic_rendering_unused_attachments VK_EXT_extended_dynamic_state
VK_EXT_extended_dynamic_state2 VK_EXT_extended_dynamic_state3 VK_EXT_external_memory_host
VK_EXT_graphics_pipeline_library VK_EXT_host_image_copy VK_EXT_host_query_reset
VK_EXT_image_2d_view_of_3d VK_EXT_image_robustness VK_EXT_image_sliced_view_of_3d
VK_EXT_index_type_uint8 VK_EXT_inline_uniform_block VK_EXT_legacy_vertex_attributes
VK_EXT_line_rasterization VK_EXT_memory_budget VK_EXT_memory_priority VK_EXT_mesh_shader
VK_EXT_multi_draw VK_EXT_multisampled_render_to_single_sampled VK_EXT_mutable_descriptor_type
VK_EXT_nested_command_buffer VK_EXT_non_seamless_cube_map VK_EXT_pageable_device_local_memory
VK_EXT_pipeline_creation_cache_control VK_EXT_pipeline_library_group_handles
VK_EXT_pipeline_protected_access VK_EXT_pipeline_robustness VK_EXT_primitive_topology_list_restart
VK_EXT_primitives_generated_query VK_EXT_private_data VK_EXT_provoking_vertex
VK_EXT_rasterization_order_attachment_access VK_EXT_sampler_filter_minmax
VK_EXT_scalar_block_layout VK_EXT_shader_atomic_float VK_EXT_shader_atomic_float2
VK_EXT_shader_demote_to_helper_invocation VK_EXT_shader_object VK_EXT_shader_replicated_composites
VK_EXT_subgroup_size_control VK_EXT_texel_buffer_alignment VK_EXT_transform_feedback
VK_EXT_vertex_attribute_divisor VK_EXT_vertex_input_dynamic_state VK_EXT_ycbcr_2plane_444_formats
VK_EXT_ycbcr_image_arrays VK_KHR_16bit_storage VK_KHR_8bit_storage VK_KHR_acceleration_structure
VK_KHR_buffer_device_address VK_KHR_compute_shader_derivatives VK_KHR_depth_stencil_resolve
VK_KHR_driver_properties VK_KHR_dynamic_rendering VK_KHR_dynamic_rendering_local_read
VK_KHR_global_priority VK_KHR_imageless_framebuffer VK_KHR_index_type_uint8
VK_KHR_line_rasterization VK_KHR_maintenance2 VK_KHR_maintenance3 VK_KHR_maintenance4
VK_KHR_maintenance5 VK_KHR_maintenance6 VK_KHR_maintenance7 VK_KHR_maintenance8 VK_KHR_multiview
VK_KHR_push_descriptor VK_KHR_ray_query VK_KHR_ray_tracing_maintenance1
VK_KHR_ray_tracing_pipeline VK_KHR_ray_tracing_position_fetch VK_KHR_sampler_ycbcr_conversion
VK_KHR_separate_depth_stencil_layouts VK_KHR_shader_atomic_int64 VK_KHR_shader_clock
VK_KHR_shader_expect_assume VK_KHR_shader_float16_int8 VK_KHR_shader_float_controls
VK_KHR_shader_float_controls2 VK_KHR_shader_integer_dot_product
VK_KHR_shader_maximal_reconvergence VK_KHR_shader_relaxed_extended_instruction
VK_KHR_shader_subgroup_extended_types VK_KHR_shader_subgroup_rotate
VK_KHR_shader_terminate_invocation VK_KHR_synchronization2 VK_KHR_timeline_semaphore
VK_KHR_uniform_buffer_standard_layout VK_KHR_variable_pointers VK_KHR_vertex_attribute_divisor
VK_KHR_vulkan_memory_model VK_KHR_zero_initialize_workgroup_memory
""".split())


def manifest_nodes():
    heads = {
        "VkPhysicalDeviceProperties2": "properties",
        "VkPhysicalDeviceMemoryProperties2": "memory",
        "VkPhysicalDeviceFeatures2": "features",
        "VkQueueFamilyProperties2": "queues",
    }
    result = {}
    for source in root.findall("feature") + root.findall("extensions/extension"):
        name = source.get("name")
        # Provisional extensions can change the ABI between revisions.
        if name == "VK_AMDX_shader_enqueue":
            condition = 'm.has("VK_AMDX_shader_enqueue", VK_AMDX_SHADER_ENQUEUE_SPEC_VERSION)'
        elif name in manifest_extensions:
            condition = f'm.has("{name}")'
        elif (source.tag == "feature" and "vulkan" in source.get("api", "").split(",")
              and source.get("number") in ("1.1", "1.2", "1.3", "1.4")):
            # Recent registries split each core version into base, compute
            # and graphics sections sharing the same API version number.
            condition = "api >= VK_API_VERSION_" + source.get("number").replace(".", "_")
        else:
            continue
        for item in source.findall("require/type"):
            t = canonical(types, item.get("name"))
            parents = set(types[t].get("structextends", "").split(",")) & heads.keys()
            for parent in parents:
                result.setdefault(t, (heads[parent], set()))[1].add(condition)
    return result


def manifest_storage(nodes):
    # Carbon emits these in reverse case-insensitive name order. Prepend
    # each supported node, keeping all storage live through serialization.
    print("struct ManifestChains {")
    for typ, (field, _) in nodes.items():
        declaration = f"std::vector<{typ}>" if field == "queues" else typ
        print(f"  {declaration} n_{typ}{{}};")
    print("  void link(DeviceManifest& m, uint32_t api) {")
    for typ in sorted(nodes, key=str.lower):
        field, conditions = nodes[typ]
        tag = fields(types[typ])[0].get("values")
        print(f"    if ({' || '.join(sorted(conditions))}) {{")
        if field == "queues":
            print(f"      n_{typ}.resize(m.queues.size());")
            print("      for (size_t i = 0; i < m.queues.size(); ++i)")
            print(f"        m.prepend(m.queues[i], n_{typ}[i], {tag});")
        else:
            print(f"      m.prepend(m.{field}, n_{typ}, {tag});")
        print("    }")
    print("  }")
    print("};")


def shapes(names, extra=()):
    todo = list(extensions) + list(extra)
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
        if kind(t) == "struct" or t in ("VkAccelerationStructureGeometryDataKHR", "VkDescriptorDataEXT"):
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


# The same successful Vulkan operations update capture and replay lifetimes.
sampler_ops = {
    "vkCreateDescriptorSetLayout": "devices[device].create(*pSetLayout, *pCreateInfo);",
    "vkDestroyDescriptorSetLayout": "devices[device].layouts.erase(descriptorSetLayout);",
    "vkAllocateDescriptorSets": "devices[device].allocate(*pAllocateInfo, pDescriptorSets);",
    "vkFreeDescriptorSets": "devices[device].free(descriptorSetCount, pDescriptorSets);",
    "vkResetDescriptorPool": "devices[device].reset(descriptorPool);",
    "vkDestroyDescriptorPool": "devices[device].reset(descriptorPool);",
    "vkDestroyDevice": "devices.erase(device);",
}


def write_member(m, prefix="", out=False, owner=None):
    n, t = m.findtext("name"), m.findtext("type")
    v = prefix + n
    if n == "imageMipTailStride":
        return f"pack(e, (a.formatProperties.flags & VK_SPARSE_IMAGE_FORMAT_SINGLE_MIPTAIL_BIT) ? VkDeviceSize(0) : {v});"
    if n == "lineStipplePattern":  # uint16_t occupying a four-byte wire slot
        return f"e.put(uint32_t({v}));"
    d = decl(m)
    if t == "VkDescriptorDataEXT":
        # Carbon stores the selected pointer token and its pointee, except
        # for acceleration structures which carry a scalar device address.
        cases = []
        for selector, member in descriptor_members():
            value = f"a.data.{member}"
            if member == "accelerationStructure":
                write = f"pack(e,{value});"
            elif member in ("pSampledImage", "pStorageImage", "pInputAttachmentImage"):
                # The sampler is ignored for these descriptor types.
                write = f"descriptor_image(e,{value});"
            else:
                write = f"pointer(e,{value},-1);"
            cases.append(f"case {selector}: {write} break;")
        cases.append('default: e.fail("unsupported descriptor type");')
        return "switch (a.type) {\n    " + "\n    ".join(cases) + "\n  }"
    if t == "VkIndirectCommandsTokenDataEXT":
        # PVR playback consumes the active union member for push and vertex
        # tokens. DRAW and DISPATCH do not carry a union payload.
        return """if (a.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_PUSH_CONSTANT_EXT && a.data.pPushConstant) {
    token(e,a.data.pPushConstant);
    pack(e,a.data.pPushConstant->updateRange);
  } else if (a.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_VERTEX_BUFFER_EXT && a.data.pVertexBuffer) {
    token(e,a.data.pVertexBuffer);
    pack(e,a.data.pVertexBuffer->vertexBindingUnit);
  } else if (a.type != VK_INDIRECT_COMMANDS_TOKEN_TYPE_DISPATCH_EXT &&
             a.type != VK_INDIRECT_COMMANDS_TOKEN_TYPE_DRAW_EXT) {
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
            if n in ("deviceName", "extensionName", "driverName", "driverInfo"):
                return f"fixed_string(e,{v});"
            if n == "priorities":
                return f"fixed_prefix(e,{v},a.priorityCount);"
            if n in ("memoryTypes", "memoryHeaps"):
                return f"fixed_prefix(e,{v},a.{n[:-1]}Count);"
            return f"fixed(e,{v});"
        return f"pack(e,{v}{special(m)});"
    if t == "char" and d.count("*") == 1:
        return f"string_value(e,{v});"
    if n == "pShaderGroupCaptureReplayHandle":
        return f'if ({v}) {{e.fail("shaderGroupCaptureReplayHandle");}} e.put(uint64_t(0));'
    if n == "ppBuildRangeInfos":
        return "ranges(e,infoCount,pInfos,ppBuildRangeInfos);"
    if owner == "VkWriteDescriptorSet" and n == "pImageInfo":
        return """if (a.pImageInfo && samplerBindings.ignoresSampler(a)) {
    token(e, a.pImageInfo);
    e.put(uint64_t(a.descriptorCount));
    for (uint32_t i = 0; i < a.descriptorCount; ++i) {
      const auto &src = a.pImageInfo[i];
      pack(e, VkDescriptorImageInfo{VK_NULL_HANDLE, src.imageView, src.imageLayout});
    }
  } else """ + f"pointer(e,a.pImageInfo,{length(m, prefix)});"
    if owner == "VkBufferCreateInfo" and n == "pQueueFamilyIndices":
        # An exclusive buffer ignores this array even with a nonzero count.
        # Carbon keeps the pointer token but serializes no indices.
        return "pointer(e,a.pQueueFamilyIndices,a.sharingMode == VK_SHARING_MODE_EXCLUSIVE ? 0 : a.queueFamilyIndexCount);"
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


# The player consumes these records without resubmitting the original queries.
# Other vkGet* calls can return undefined data even when they succeed.
queries = {
    "vkEnumerateDeviceExtensionProperties",
    "vkGetPhysicalDeviceProperties",
    "vkGetPhysicalDeviceMemoryProperties",
    "vkGetPhysicalDeviceFeatures",
    "vkGetPhysicalDeviceQueueFamilyProperties",
    "vkGetPhysicalDeviceFormatProperties",
    "vkGetPhysicalDeviceFormatProperties2",
    "vkGetPhysicalDeviceExternalBufferProperties",
    "vkGetPhysicalDeviceFeatures2", "vkGetPhysicalDeviceFeatures2KHR",
    "vkGetPhysicalDeviceProperties2", "vkGetPhysicalDeviceProperties2KHR",
    "vkGetDescriptorSetLayoutSupport",
    "vkGetBufferMemoryRequirements", "vkGetImageMemoryRequirements",
    "vkGetImageSparseMemoryRequirements", "vkGetImageSubresourceLayout",
    "vkGetPhysicalDeviceSparseImageFormatProperties",
    "vkGetPhysicalDeviceSurfaceSupportKHR", "vkGetPhysicalDeviceSurfaceCapabilitiesKHR",
    "vkGetPhysicalDeviceSurfaceFormatsKHR", "vkGetPhysicalDeviceSurfacePresentModesKHR",
    "vkGetAccelerationStructureBuildSizesKHR",
    "vkSetDebugUtilsObjectNameEXT",
    "vkCmdBeginDebugUtilsLabelEXT", "vkCmdEndDebugUtilsLabelEXT",
    "vkCmdInsertDebugUtilsLabelEXT",
    "vkQueueBeginDebugUtilsLabelEXT", "vkQueueEndDebugUtilsLabelEXT",
}


def forwards(names):
    for n in names:
        c = commands[canonical(commands, n)]
        ps = fields(c)
        params = ", ".join(decl(m) for m in ps)
        args = ", ".join(m.findtext("name") for m in ps)
        ret = c.findtext("proto/type")
        print(f"static VKAPI_ATTR {ret} VKAPI_CALL hook_{n}({params}) {{")
        # Snapshot capacity only for array queries with a non-null output.
        array = next((m for m in ps if n in queries and m.get("len") and
                      "const" not in decl(m)), None)
        if array is not None:
            pointer, count = array.findtext("name"), array.get("len")
            print(f"  uint32_t capacity = {pointer} && {count} ? *{count} : 0;")
        if n == "vkGetImageSubresourceLayout":
            # Single-layer 2D images may have undefined array and depth pitches.
            print("  VkSubresourceLayout layout{};")
            args = args.replace("pLayout", "pLayout ? &layout : nullptr")
        print(f'  {"auto result = " if ret != "void" else ""}forward_vk<PFN_{n}>("{n}",{args});')
        if n == "vkGetImageSubresourceLayout":
            print("  if (!pLayout) return;")
            print("  *pLayout = layout;")
        if n == "vkGetMemoryFdKHR":
            # A failed export leaves the output descriptor undefined.
            print("  if (result != VK_SUCCESS) return result;")
        if n in queries:
            leave = "return result;" if ret != "void" else "return;"
            if ret == "VkResult":
                print(f"  if (result != VK_SUCCESS) {leave}")
            if n == "vkGetAccelerationStructureBuildSizesKHR":
                print("""
  SizeQuery query;
  if (buildType != VK_ACCELERATION_STRUCTURE_BUILD_TYPE_DEVICE_KHR ||
      !pBuildInfo || !pMaxPrimitiveCounts || !pSizeInfo || pSizeInfo->pNext ||
      !query.init(*pBuildInfo)) return;
  pBuildInfo = &query.info;""")
            if n == "vkEnumerateDeviceExtensionProperties":
                print("  if (pLayerName) return result;")
            if n == "vkGetDescriptorSetLayoutSupport":
                # Variable descriptor count output chains need a separate codec.
                print("  if (!pCreateInfo || !pSupport || pSupport->pNext) return;")
            if array is not None:
                print(f"  if (!{count} || ({pointer} && (*{count} > capacity || *{count} > 4096))) {leave}")
            if n.startswith(("vkGetPhysicalDeviceFeatures2", "vkGetPhysicalDeviceProperties2",
                             "vkGetPhysicalDeviceFormatProperties2")):
                output = ps[-1].findtext("name")
                print(f"  if (!{output} || !query_chain({output}->pNext)) return;")
            if "DebugUtils" in n and len(ps) > 1:
                label = ps[-1].findtext("name")
                print(f"  if (!{label} || {label}->pNext) {leave}")
        if n == "vkCreateInstance":
            print("  DeviceManifest manifest;")
            print("  ManifestChains nodes;")
            print("  if (result == VK_SUCCESS && !manifest.query(*pInstance, *pCreateInfo, nodes))")
            print('    Event().fail("missing physical device capabilities");')
        if n == "vkCreateImage":
            print("""
  std::vector<VkSparseImageMemoryRequirements> sparse;
  if (result == VK_SUCCESS && (pCreateInfo->flags & VK_IMAGE_CREATE_SPARSE_RESIDENCY_BIT))
      sparse = sparse_requirements(device, *pImage);""")
        if n == "vkCmdExecuteGeneratedCommandsEXT":
            print("""
  VkDevice owner = VK_NULL_HANDLE;
  full_layer::resolve<PFN_vkCmdExecuteGeneratedCommandsEXT>(
      "vkCmdExecuteGeneratedCommandsEXT", commandBuffer, &owner);""")
        print("  Event e;")
        if n == "vkCmdPushDescriptorSetWithTemplate2":
            # Carbon 0.17 cannot read its repeated pData token. With no
            # extension chain the original command carries identical arguments.
            print("""
  const auto *info = pPushDescriptorSetWithTemplateInfo;
  if (!info || info->sType != VK_STRUCTURE_TYPE_PUSH_DESCRIPTOR_SET_WITH_TEMPLATE_INFO || info->pNext) {
    e.fail("unsupported push template chain");
    return;
  }
  e.opcode(%s);
  pack(e, commandBuffer);
  pack(e, info->descriptorUpdateTemplate);
  pack(e, info->layout);
  pack(e, info->set);
  pack_push(e, info->descriptorUpdateTemplate, info->layout, info->set, info->pData);
}""" % hex(opcodes["vkCmdPushDescriptorSetWithTemplate"]))
            continue
        if n == "vkCreateIndirectCommandsLayoutEXT":
            print("""
  auto portable = *pCreateInfo;
  if (result == VK_SUCCESS &&
      full_layer::recorder().allocations[device].dgc.split(*pIndirectCommandsLayout, portable))
    pCreateInfo = &portable;""")
        elif n == "vkCmdExecuteGeneratedCommandsEXT":
            print("""
  auto &state = full_layer::recorder().allocations[owner];
  if (state.dgc.layouts.count(pGeneratedCommandsInfo->indirectCommandsLayout)) {
    DgcVertex::Binding b{};
    if (isPreprocessed || !state.dgc.resolve(*pGeneratedCommandsInfo, state.maps, b)) {
      e.fail("unsupported generated vertex binding");
      return;
    }
    // Each wire call advances the UID used by later external data.
    Event bind;
    bind.opcode(%s);
    pack(bind,commandBuffer);
    pack(bind,b.unit);
    pack(bind,uint32_t(1));
    pointer(bind,&b.buffer,1);
    pointer(bind,&b.offset,1);
    pointer(bind,&b.size,1);
    pointer(bind,&b.stride,1);
  }""" % hex(opcodes["vkCmdBindVertexBuffers2"]))
        elif n in ("vkGetBufferDeviceAddress", "vkGetBufferDeviceAddressKHR"):
            print("  full_layer::recorder().allocations[device].dgc.queried(pInfo->buffer, result);")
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
        if n == "vkUpdateDescriptorSets":
            print("  samplerBindings.updating = &samplerBindings.devices[device];")
        print(f"  e.opcode({opcodes[n]:#x});")
        outputs = []
        for m in ps:
            if n == "vkCmdPushDescriptorSetWithTemplate" and m.findtext("name") == "pData":
                print("  pack_push(e,descriptorUpdateTemplate,layout,set,pData);")
            elif n == "vkUpdateDescriptorSetWithTemplate" and m.findtext("name") == "pData":
                print("  pack_template(e,pushTemplates.findSet(descriptorUpdateTemplate),pData);")
            elif "*" in decl(m) and "const" not in decl(m):
                if n == "vkGetDescriptorEXT":
                    print("  descriptor_output(e,device,pDescriptor,dataSize);")
                else:
                    print("  token(e," + m.findtext("name") + ");")
                outputs.append(m)
            else:
                print("  " + write_member(m))
        if ret != "void":
            print("  e.put(result);")
        for m in outputs:
            print("  " + write_member(m, out=True))
        if n == "vkUpdateDescriptorSets":
            print("  samplerBindings.updating = nullptr;")
        if n in sampler_ops:
            guard = "if (result == VK_SUCCESS) " if ret == "VkResult" else ""
            print("  " + guard + "samplerBindings." + sampler_ops[n])
        if n == "vkCreateInstance":
            print("  if (result == VK_SUCCESS) device_manifest(e, *pInstance, manifest);")
        elif n in (
            "vkAllocateMemory",
            "vkCreateBuffer",
            "vkCreateAccelerationStructureKHR",
            "vkCreateRayTracingPipelinesKHR",
        ):
            print("  e.put(uint64_t(0));")
        if n == "vkCreateImage":
            print("""
  if (result == VK_SUCCESS) {
    auto req = full_image_requirements(device, *pImage);
    full_layer::recorder().allocations[device].createdImage(*pImage, *pCreateInfo, req.size);
    requirements(e, 1, device, *pImage, req, sparse);
  }""")
        elif n == "vkCreateBuffer":
            print("  if (result == VK_SUCCESS) full_layer::recorder().allocations[device].dgc.created(*pBuffer, *pCreateInfo);")
            print("  if (result == VK_SUCCESS) requirements(e,2,device,*pBuffer,full_buffer_requirements(device,*pBuffer));")
        elif n == "vkCreateDescriptorUpdateTemplate":
            print("""
  if (result == VK_SUCCESS) {
    if (!PushTemplates::supported(pCreateInfo)) e.fail("unsupported descriptor template");
    else pushTemplates.remember(*pDescriptorUpdateTemplate,pCreateInfo);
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
    names = [n for n in opcodes if n in queries or not skip_record(n)]
    nodes = manifest_nodes()
    structures = shapes(names + [
        "vkEnumerateDeviceExtensionProperties", "vkGetPhysicalDeviceProperties2",
        "vkGetPhysicalDeviceMemoryProperties2", "vkGetPhysicalDeviceFeatures2",
        "vkGetPhysicalDeviceQueueFamilyProperties2",
    ], nodes)
    structures.remove("VkPushDescriptorSetWithTemplateInfo")  # encoded by the command wrapper
    print("#ifndef VK_ENABLE_BETA_EXTENSIONS\n#define VK_ENABLE_BETA_EXTENSIONS\n#endif")
    print('#include "full_layer.hpp"')
    manifest_storage(nodes)
    for t in structures:
        print(f"static void pack(Event&, const {t}&);")
    print('#include "pack.hpp"')
    print('#include "immutable_samplers.hpp"')
    print("static SamplerBindings samplerBindings;")
    for t in structures:
        print(f"static void pack(Event& e, const {t}& a) {{")
        for m in fields(types[t]):
            print("  " + write_member(m, "a.", owner=t))
        print("}")
    print("static bool pack_chain(Event& e, const VkBaseInStructure* p) { switch(p->sType) {")
    for t in dict.fromkeys([*extensions, *nodes]):
        tag = fields(types[t])[0].get("values")
        # Querying more device properties must not widen the set of inputs
        # accepted for application commands. Their player has its own codec.
        if t in carbon_omitted_features:
            print(f"""  case {tag}: {{
    const char *compat = std::getenv("MTK_FULL_PVR_2026_R2");
    if (compat && std::strcmp(compat, "1") == 0 && !e.inManifest) {{
      e.put(uint32_t(0xefffffff));
      chain(e, p->pNext);
      e.put(p->sType);
    }} else {{
      pack(e, *reinterpret_cast<const {t}*>(p));
    }}
    return true;
  }}""")
            continue
        guard = "" if t in extensions else "if (!e.inManifest) return false; "
        print(f"  case {tag}: {guard}pack(e,*reinterpret_cast<const {t}*>(p)); return true;")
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
