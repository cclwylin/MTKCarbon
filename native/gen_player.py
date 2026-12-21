"""Generate the matching headless player from the same registry and opcode list."""

import json
import sys

from gen_full import (
    canonical,
    carbon_omitted_features,
    commands,
    decl,
    descriptor_members,
    extensions,
    fields,
    length,
    opcodes,
    shapes,
    sampler_ops,
    skip_record,
    special,
    types,
)

# A frame project calls the same typed decoders in source order, without a
# binary command loop. Only auxiliary records retain the switch below.
frame_api = len(sys.argv) == 4 and sys.argv[2] == "--frame-api"
names = [
    n
    for n in opcodes
    if (not skip_record(n) or "DebugUtils" in n)
    and n not in ("vkCreateInstance", "vkEnumeratePhysicalDevices")
]
# Vulkan output queries are consumed but never submitted. Walk the serialized
# pNext chain with the same bounded object decoder as command inputs.
extensions.extend(
    """
VkPhysicalDeviceProtectedMemoryFeatures
VkMemoryDedicatedRequirements
VkSamplerYcbcrConversionImageFormatProperties
VkPhysicalDevicePointClippingProperties
VkPhysicalDeviceDescriptorIndexingProperties
VkPhysicalDeviceRobustness2PropertiesEXT
VkPhysicalDeviceSubgroupProperties
VkPhysicalDeviceSubgroupSizeControlProperties
VkPhysicalDeviceMaintenance3Properties
VkPhysicalDeviceMaintenance4Properties
VkPhysicalDeviceMaintenance5Properties
VkPhysicalDeviceMaintenance6Properties
VkPhysicalDeviceDepthStencilResolveProperties
VkPhysicalDeviceAccelerationStructurePropertiesKHR
VkPhysicalDeviceTransformFeedbackPropertiesEXT
VkPhysicalDeviceInlineUniformBlockProperties
VkPhysicalDeviceFloatControlsProperties
VkPhysicalDeviceIDProperties
VkPhysicalDeviceDriverProperties
VkPhysicalDeviceVulkan11Properties
VkPhysicalDeviceVulkan12Properties
VkPhysicalDeviceVulkan13Properties
VkPhysicalDeviceMeshShaderPropertiesEXT
VkPhysicalDeviceGraphicsPipelineLibraryPropertiesEXT
VkPhysicalDeviceConservativeRasterizationPropertiesEXT
VkPhysicalDeviceSampleLocationsPropertiesEXT
VkPhysicalDeviceDescriptorBufferPropertiesEXT
VkPhysicalDeviceLineRasterizationProperties
VkPhysicalDeviceFragmentShadingRatePropertiesKHR
VkPhysicalDeviceShaderObjectPropertiesEXT
""".split()
)
extensions = [canonical(types, t) for t in extensions]
structures = shapes(
    names
    + [
        "vkGetPhysicalDeviceProperties2",
        "vkGetPhysicalDeviceExternalBufferProperties",
        "vkGetPhysicalDeviceFormatProperties2",
        "vkCreateInstance",
        "vkGetPhysicalDeviceImageFormatProperties2",
        "vkGetBufferMemoryRequirements2",
        "vkGetDescriptorSetLayoutSupport",
    ]
)


def read_member(m, prefix=""):
    n, t = m.findtext("name"), m.findtext("type")
    v = prefix + n
    if n == "lineStipplePattern":  # uint16_t occupying a four-byte wire slot
        return f"{v} = uint16_t(s.get<uint32_t>());"
    if t == "VkDescriptorDataEXT":
        members = {m.findtext("name"): m for m in fields(types[t])}
        cases = []
        for selector, member in descriptor_members():
            if member in ("pSampledImage", "pStorageImage", "pInputAttachmentImage"):
                read = f"a.data.{member}=read_descriptor_image(s);"
            else:
                read = read_member(members[member], "a.data.")
            cases.append(f"case {selector}: {read} break;")
        cases.append('default: throw std::runtime_error("unsupported descriptor type");')
        return "switch (a.type) {\n    " + "\n    ".join(cases) + "\n  }"
    if t == "VkIndirectCommandsTokenDataEXT":
        # Some vendor captures omit the active union before the offset.
        # Only accept that form for a zero offset and an immediate next
        # header. recoverToken then checks the layout and pipeline evidence.
        return """if ((a.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_PUSH_CONSTANT_EXT ||
       a.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_VERTEX_BUFFER_EXT) &&
      (s.peek<uint32_t>() != 0 || s.peek<uint32_t>(4) != VK_STRUCTURE_TYPE_INDIRECT_COMMANDS_LAYOUT_TOKEN_EXT)) {
    s.require(s.get<uint64_t>(), "missing indirect token data");
    if (a.type == VK_INDIRECT_COMMANDS_TOKEN_TYPE_VERTEX_BUFFER_EXT) {
      auto token = s.alloc<VkIndirectCommandsVertexBufferTokenEXT>();
      unpack(s,token->vertexBindingUnit);
      a.data.pVertexBuffer = token;
    } else {
      auto token = s.alloc<VkIndirectCommandsPushConstantTokenEXT>();
      unpack(s,token->updateRange);
      a.data.pPushConstant = token;
    }
  }"""
    if n == "pNext":
        return f"{v}=read_chain(s);"
    if t == "VkAllocationCallbacks" or n in ("ppGeometries", "pShaderGroupCaptureReplayHandle"):
        return f's.require(!s.get<uint64_t>(), "unexpected {n}");'
    if t == "VkAccelerationStructureGeometryDataKHR":
        return "read_geometry(s,a);"
    d = decl(m)
    if "*" not in d:
        if "[" in (m.find("name").tail or ""):
            return f"read_fixed(s,{v});"
        if t == "VkDeviceAddress" or special(m):
            return f"{v}{special(m)}=s.addresses.translate(s.get<uint64_t>());"
        return f"unpack(s,{v});"
    if n == "pQueueFamilyIndices":
        # On dEQP, the pointer is nonnull but ignored under EXCLUSIVE.
        # Carbon serializes a zero-length array even with queueFamilyIndexCount=1.
        return f"{v}=read_families(s,a);"
    if n == "ppBuildRangeInfos":
        return f"{v}=read_ranges(s,infoCount,pInfos);"
    size = length(m, prefix)
    if t == "char":
        if d.count("*") == 2:
            return f"{v}=s.strings({size});"
        return f"{v}=s.string();"
    if t == "void":
        return f"{v}=s.blob({size},{str(n == 'pValues' or (n == 'pData' and not prefix)).lower()});"
    assert d.count("*") == 1, (d, n)
    return f"{v}=read_pointer<{t}>(s,{size or '-1'});"


def command(n):
    c = commands[canonical(commands, n)]
    ret = c.findtext("proto/type")
    params = fields(c)
    args = ", ".join(m.findtext("name") for m in params)
    if frame_api:
        print(f"void {n}(Stream& s) {{")
        # Frame projects call these functions directly without the replay loop.
        print(f"  s.op = {opcodes[n]:#x};")
    else:
        print(f"case {opcodes[n]:#x}: {{")
    print(f'  s.name="{n}";')
    out = []
    for m in params:
        d = decl(m)
        key = m.findtext("name")
        if n == "vkUpdateDescriptorSetWithTemplate" and key == "pData":
            print('  s.require(descriptorSet, "missing template destination set");')
            print("  auto pData=read_template(s,s.pushTemplates.findSet(descriptorUpdateTemplate));")
            continue
        if n == "vkCmdPushDescriptorSetWithTemplate" and key == "pData":
            print("  auto pData=read_push(s,descriptorUpdateTemplate,layout,set);")
            continue
        if n == "vkUpdateDescriptorSets" and key == "pDescriptorWrites":
            print("  s.samplerBindings.updating = &s.samplerBindings.devices[device];")
            print(f"  {d}{{}}; " + read_member(m))
            print("  s.samplerBindings.updating = nullptr;")
            continue
        if n == "vkBeginCommandBuffer" and key == "pBeginInfo":
            print("  auto pBeginInfo=read_begin(s,commandBuffer);")
            continue
        if n == "vkCmdSetBlendConstants" and key == "blendConstants":
            print('  s.require(s.get<uint64_t>(), "missing blend constants");')
            print("  float blendConstants[4]; for (auto &v : blendConstants) unpack(s,v);")
            continue
        if "*" in d and "const" not in d:
            if n == "vkGetDescriptorEXT":
                print("  auto descriptorToken=s.get<uint64_t>();")
            else:
                print(f"  bool has_{key}=s.get<uint64_t>()!=0;")
            out.append(m)
        else:
            print(f"  {d}{{}}; " + read_member(m))
    if ret != "void":
        print(f"  auto recorded=s.get<{ret}>();")
    for m in out:
        key, t = m.findtext("name"), m.findtext("type")
        if n == "vkGetDescriptorEXT":
            print('  s.require(pDescriptorInfo && pDescriptorInfo->sType==VK_STRUCTURE_TYPE_DESCRIPTOR_GET_INFO_EXT, "missing descriptor info");')
            print("  s.checkDescriptorSize(device,*pDescriptorInfo,dataSize);")
            print("  auto expected=s.bytes(dataSize); auto pDescriptor=s.alloc<unsigned char>(dataSize);")
            continue
        if t == "VkDeviceSize":
            print(f'  s.require(has_{key},"missing descriptor layout result");')
            print(f"  auto expected=s.get<VkDeviceSize>(); auto {key}=s.alloc<VkDeviceSize>();")
            continue
        if n == "vkGetMemoryFdKHR" and key == "pFd":
            print('  s.require(has_pFd && recorded==VK_SUCCESS, "missing memory fd");')
            print("  auto pFd=s.exportFd(device,pGetFdInfo,s.get<int>());")
            continue
        if key == "pData":
            print('  s.require(has_pData && dataSize<=1048576, "shader group size");')
            print("  auto expected=s.bytes(dataSize); auto pData=s.alloc<unsigned char>(dataSize);")
            continue
        if key == "ppData":
            print(
                '  s.require(has_ppData, "missing mapped pointer"); void* mapped=nullptr; auto ppData=&mapped;'
            )
            print("  auto mappedToken=s.get<uint64_t>();")
            continue
        length_expr = length(m)
        elem_count = length_expr or "1"
        print(f"  auto {key}=has_{key}?s.alloc<{t}>({elem_count}):nullptr;")
        if length_expr:
            print(f"  if({key}) s.count({elem_count});")
        if t == "uint32_t":
            print(f'  s.require({key}!=nullptr,"missing result"); *{key}=s.get<uint32_t>();')
            print(f"  auto original_{key}=*{key};")
        else:
            print(f"  auto tokens_{key}=s.handles({key}?{elem_count}:0);")
    if n in (
        "vkCreateBuffer",
        "vkAllocateMemory",
        "vkCreateAccelerationStructureKHR",
        "vkCreateRayTracingPipelinesKHR",
    ):
        print("  s.skip(8);")
    if n == "vkCreateSwapchainKHR":
        print('  const auto expectedImages = s.get<uint32_t>();')
        print('  s.require(expectedImages && expectedImages <= 32, "invalid swapchain image count");')
    if "DebugUtils" in n:
        for m in params:
            print("  (void)" + m.findtext("name") + ";")
        if ret != "void":
            print("  (void)recorded;")
        print("}" if frame_api else "  break; }")
        return
    if n == "vkCreateDevice":
        print('  s.require(pCreateInfo && pDevice, "missing logical device");')
        # PVRCarbon advertises debugging extensions that the bare ICD does not.
        # The generated replay ignores debug events and has its own instance.
        print("""
  VkDeviceCreateInfo ci=*pCreateInfo;
  if(ci.enabledExtensionCount) {
    s.require(ci.ppEnabledExtensionNames && ci.enabledExtensionCount<4096, "missing device extension list");
    auto extensions=s.alloc<const char*>(ci.enabledExtensionCount);
    uint32_t count=0;
    for(uint32_t i=0;i<ci.enabledExtensionCount;++i){
      auto name=ci.ppEnabledExtensionNames[i];
      s.require(name!=nullptr,"empty extension name");
      if(std::strcmp(name,"VK_EXT_debug_marker") && std::strcmp(name,"VK_EXT_debug_utils"))
        extensions[count++]=name;
    }
    ci.enabledExtensionCount=count;
    ci.ppEnabledExtensionNames=extensions;
  }
  pCreateInfo=&ci;
""")
    if n == "vkQueuePresentKHR":
        print('  s.require(++s.presents<=1000, "too many presents");')
    if n == "vkCreateSwapchainKHR":
        print(
            '  s.require(pCreateInfo && pCreateInfo->imageExtent.width && pCreateInfo->imageExtent.height && pCreateInfo->imageExtent.width<=4096 && pCreateInfo->imageExtent.height<=4096, "unsupported dimensions");'
        )
    if n == "vkAllocateMemory":
        print(
            '  s.require(pAllocateInfo && pAllocateInfo->allocationSize<=(1ull<<30), "memory allocation size");'
        )
        print("  Stream::Descriptor imported; s.importFd(device,pAllocateInfo,imported);")
    if n == "vkCmdPushDescriptorSetWithTemplate2":
        print('  s.require(pPushDescriptorSetWithTemplateInfo, "missing push template info");')
    if n == "vkCreateDescriptorUpdateTemplate":
        print('  s.require(pDescriptorUpdateTemplate && PushTemplates::supported(pCreateInfo), "unsupported descriptor template");')
    if n == "vkCreateIndirectCommandsLayoutEXT":
        print("  s.recoverToken(pCreateInfo);")
    if n in ("vkWaitForFences", "vkWaitSemaphoresKHR", "vkAcquireNextImageKHR"):
        print("  timeout=std::min<uint64_t>(timeout,120000000000ull);")
    print(f'  auto fn=s.proc<PFN_{n}>("{n}",{params[0].findtext("name")});')
    print(f"  {'auto result=' if ret != 'void' else ''}fn({args});")
    if n == "vkAllocateMemory":
        # Vulkan consumes the duplicated fd only on successful import.
        print("  if(result==VK_SUCCESS) imported.fd=-1;")
    if n == "vkGetMemoryFdKHR":
        # A failed export leaves the output undefined. Never close that value.
        print("  if(result!=VK_SUCCESS) *pFd=-1;")
    if ret == "VkResult":
        print('  s.require(result==recorded && result>=0,"Vulkan result mismatch");')
    if n == "vkCreateSwapchainKHR":
        print("""
  uint32_t imageCount = 0;
  auto countImages = s.proc<PFN_vkGetSwapchainImagesKHR>("vkGetSwapchainImagesKHR", device);
  s.require(countImages(device, *pSwapchain, &imageCount, nullptr) == VK_SUCCESS &&
            imageCount == expectedImages, "driver swapchain image count mismatch");
""")
    if ret == "VkDeviceAddress":
        member = (
            "buffer"
            if n in ("vkGetBufferDeviceAddress", "vkGetBufferDeviceAddressKHR")
            else "accelerationStructure"
        )
        print(f"  s.originalAddress[uint64_t(pInfo->{member})]=recorded;")
        print(f"  s.addresses.remember(recorded,result,s.sizes.at(uint64_t(pInfo->{member})));")
    for m in out:
        key, t = m.findtext("name"), m.findtext("type")
        if n == "vkGetDescriptorEXT":
            print("  s.writeDescriptor(descriptorToken,dataSize,expected,pDescriptor);")
        elif t == "VkDeviceSize":
            print(f'  s.require(*{key}==expected,"descriptor layout mismatch");')
        elif n == "vkGetMemoryFdKHR" and key == "pFd":
            print('  s.require(*pFd>=0, "invalid exported memory fd");')
        elif key == "ppData":
            print("  s.map(mappedToken,memory,offset,size,mapped);")
        elif key == "pData":
            print('  s.require(!memcmp(pData,expected,dataSize),"different opaque shader groups");')
        elif t == "uint32_t":
            print(f'  s.require(original_{key}==*{key},"swapchain image count/index mismatch");')
        else:
            print(f"  s.bind(tokens_{key},{key});")
    post = {
        "vkCreateImageView": "s.rememberConversion(*pView,*pCreateInfo);",
        "vkDestroyImageView": "s.convertedViews.erase(imageView);",
        "vkCreateDescriptorUpdateTemplate": "s.pushTemplates.remember(*pDescriptorUpdateTemplate,pCreateInfo);",
        "vkDestroyDescriptorUpdateTemplate": "s.pushTemplates.layouts.erase(descriptorUpdateTemplate);",
        "vkCreatePipelineLayout": "s.saveRange(*pPipelineLayout, pCreateInfo);",
        "vkDestroyPipelineLayout": "s.forgetLayout(pipelineLayout);",
        "vkCreateGraphicsPipelines": """for (uint32_t i=0; i<createInfoCount; ++i)
    s.saveVertexBinding(pPipelines[i], pCreateInfos[i]);""",
        "vkDestroyPipeline": "s.vertexBindings.erase(pipeline);",
        "vkCreateDevice": "s.owners[uint64_t(*pDevice)]=*pDevice; s.physicalDevices[*pDevice]=physicalDevice;",
        "vkGetDeviceQueue": "s.owners[uint64_t(*pQueue)]=device;",
        "vkAllocateCommandBuffers": """for(auto i=0u;i<tokens_pCommandBuffers.size();++i) {
    s.owners[uint64_t(pCommandBuffers[i])]=device;
    if(pAllocateInfo->level==VK_COMMAND_BUFFER_LEVEL_PRIMARY)
      s.primaryBuffers[pCommandBuffers[i]]=pAllocateInfo->commandPool;
  }""",
        "vkFreeCommandBuffers": """for(auto i=0u;i<commandBufferCount;++i) {
    s.owners.erase(uint64_t(pCommandBuffers[i]));
    s.primaryBuffers.erase(pCommandBuffers[i]);
  }""",
        "vkDestroyCommandPool": "s.forgetPrimaries(device,commandPool);",
        "vkDestroyDevice": "s.retire(device);",
        "vkDestroyBuffer": "s.forgetAddress(uint64_t(buffer));",
        "vkDestroyAccelerationStructureKHR": "s.forgetAddress(uint64_t(accelerationStructure));",
        "vkDestroyInstance": "s.retire(instance);",
        "vkAllocateMemory": "s.sizes[uint64_t(*pMemory)]=pAllocateInfo->allocationSize;",
        "vkCreateBuffer": "s.sizes[uint64_t(*pBuffer)]=pCreateInfo->size;",
        "vkCreateAccelerationStructureKHR": "s.sizes[uint64_t(*pAccelerationStructure)]=pCreateInfo->size;",
        "vkUnmapMemory": "s.unmap(memory);",
        "vkFreeMemory": "s.unmap(memory); s.forgetExports(device,memory);",
    }
    if n in sampler_ops:
        print("  s.samplerBindings." + sampler_ops[n])
    if n in post:
        print("  " + post[n])
    print("}" if frame_api else "  break; }")


if frame_api:
    print('#include "commands.hpp"')
print('#include "stream.hpp"')
for t in structures:
    print(f"static void unpack(Stream&, {t}&);")
print('#include "unpack.hpp"')
for t in structures:
    print(f"static void unpack(Stream& s, {t}& a) {{")
    for m in fields(types[t]):
        if t == "VkPushDescriptorSetWithTemplateInfo" and m.findtext("name") == "pData":
            print('  s.require(a.sType==VK_STRUCTURE_TYPE_PUSH_DESCRIPTOR_SET_WITH_TEMPLATE_INFO && !a.pNext, "invalid push template info");')
            print('  a.pData=read_push(s,a.descriptorUpdateTemplate,a.layout,a.set,true);')
        elif t == "VkWriteDescriptorSet" and m.findtext("name") == "pImageInfo":
            print("""  if (s.samplerBindings.ignoresSampler(a)) {
    s.require(s.get<uint64_t>(), "missing descriptor image data");
    s.count(a.descriptorCount);
    auto images = s.alloc<VkDescriptorImageInfo>(a.descriptorCount);
    for (uint32_t i = 0; i < a.descriptorCount; ++i) {
      s.skip(sizeof(uint64_t));
      images[i].sampler = VK_NULL_HANDLE;
      unpack(s, images[i].imageView);
      unpack(s, images[i].imageLayout);
    }
    a.pImageInfo = images;
  } else """ + read_member(m, "a."))
        else:
            print("  " + read_member(m, "a."))
    if t == "VkMutableDescriptorTypeCreateInfoEXT":
        print('  s.require(!a.mutableDescriptorTypeListCount || a.pMutableDescriptorTypeLists, "missing mutable descriptor lists");')
    if t == "VkMutableDescriptorTypeListEXT":
        print('  s.require(!a.descriptorTypeCount || a.pDescriptorTypes, "missing mutable descriptor types");')
    print("}")
print("static void* read_chain(Stream& s) { if(!s.get<uint64_t>()) return nullptr;")
print('  s.require(++s.depth<128,"extension chain too deep"); void* result=nullptr;')
print("  switch(s.peek<uint32_t>()) {")
print("  case 47: case 48: s.skip(4); break;")
print("""  case 0xefffffff: {
    // Carbon 2026 R2 emits a marker, the rest of the chain, then only
    // the original sType. No feature values were captured for this node.
    s.require(s.op == 0x0400000b, "unexpected device feature marker");
    s.skip(4);
    result = read_chain(s);
    switch (s.get<uint32_t>()) {
""")
for name, tag in carbon_omitted_features.items():
    print(f"      case {tag}: // {name}")
print("""        break;
      default: throw std::runtime_error("unknown omitted device feature");
    }
    break;
  }""")
for t in extensions:
    tag = fields(types[t])[0].get("values")
    print(f"  case {tag}: result=read_object<{t}>(s); break;")
print('  default: throw std::runtime_error("unhandled pNext "+std::to_string(s.peek<uint32_t>())); }')
print("  --s.depth; return result; }")
if frame_api:
    with open(sys.argv[3], "w") as index:
        json.dump({opcodes[n]: n for n in names}, index)
    print("namespace captured {")
else:
    print("static void replay(Stream& s, uint32_t op) { switch(op) {")
for n in names:
    command(n)
if frame_api:
    print("void auxiliary(Stream& s, uint32_t op) { s.op = op; switch(op) {")
print("""
case 0x04000000: {
    s.name="vkCreateInstance";
    auto ci=read_pointer<VkInstanceCreateInfo>(s);
    s.require(ci && ci->sType==VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO &&
              !s.get<uint64_t>() && s.get<uint64_t>() && s.get<VkResult>()==VK_SUCCESS,
              "invalid additional instance");
    auto id=s.get<uint64_t>();
    s.require(id && s.get<uint32_t>()==0x04020000 && s.get<uint64_t>()==id &&
              s.get<uint64_t>()==1, "expected single physical device");
    auto physical=s.get<uint64_t>();
    s.require(physical && s.instanceOf.size()<32, "additional instance limit");
    s.create(id, physical, ci->pApplicationInfo ? ci->pApplicationInfo->apiVersion : VK_API_VERSION_1_0);
    // Skip the per-instance ICD manifest, anchored to the new instance token
    // and the first enumeration. As for the initial instance, limit to 1 MiB.
    auto start=s.position;
    while(true) {
        auto next=s.peek<uint32_t>();
        if ((next==0x0400010e || next==0x04000002) && s.peek<uint64_t>(4)==id) break;
        s.require(s.position-start < (1u<<20), "missing instance enumeration");
        s.skip(4);
    }
    break;
}
case 0x0400010f:
    s.name="vkGetBufferMemoryRequirements2";
    s.skip(8);
    s.require(read_pointer<VkBufferMemoryRequirementsInfo2>(s), "missing buffer info");
    s.require(read_pointer<VkMemoryRequirements2>(s), "missing memory requirements");
    break;
case 0x04000110: {
    // The query result describes the recording device. Consume both structures
    // without issuing a new query or changing the following layout creation.
    s.name="vkGetDescriptorSetLayoutSupport";
    s.require(s.lookup(s.get<uint64_t>()), "missing descriptor layout device");
    auto ci=read_pointer<VkDescriptorSetLayoutCreateInfo>(s);
    s.require(ci && ci->sType==VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO &&
              (!ci->bindingCount || ci->pBindings), "invalid descriptor layout info");
    auto result=read_pointer<VkDescriptorSetLayoutSupport>(s);
    s.require(result && result->sType==VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_SUPPORT &&
              !result->pNext && result->supported<=VK_TRUE, "invalid descriptor layout support");
    break;
}
case 0x04000115:
    s.name="vkGetPhysicalDeviceExternalBufferProperties";
    s.skip(8);
    s.require(read_pointer<VkPhysicalDeviceExternalBufferInfo>(s), "missing external buffer info");
    s.require(read_pointer<VkExternalBufferProperties>(s), "missing external buffer properties");
    break;
case 0x04000119:
    s.name="vkGetPhysicalDeviceFormatProperties2";
    s.skip(8 + 4); // physical device token and VkFormat
    s.require(read_pointer<VkFormatProperties2>(s), "missing format properties");
    break;
case 0x0400011a:
    s.name="vkGetPhysicalDeviceImageFormatProperties2";
    s.skip(8);
    s.require(read_pointer<VkPhysicalDeviceImageFormatInfo2>(s), "missing format info");
    s.require(s.get<uint64_t>(), "missing image properties");
    s.skip(sizeof(VkResult));
    read_object<VkImageFormatProperties2>(s);
    break;
case 0x040000bf:
case 0x04000118:
    s.name="vkGetPhysicalDeviceFeatures2";
    s.skip(8);
    s.require(read_pointer<VkPhysicalDeviceFeatures2>(s), "missing features");
    break;
case 0x040000c0:
case 0x0400011c:
    s.name="vkGetPhysicalDeviceProperties2";
    s.skip(8);
    s.require(read_pointer<VkPhysicalDeviceProperties2>(s), "missing properties");
    break;
default: s.other(op); } }
""")
if frame_api:
    print("} // namespace captured")
    print('#include "vulkan_assets.hpp"')
    print('#include "vulkan_main.hpp"')
else:
    print('#include "play_main.hpp"')
