"""Read the single-window Vulkan setup snapshot variant of Carbon 0.17.

Use the Vulkan registry for parameter order, native/pack.hpp for wire types
and native/opcodes.json for command IDs. The window setup records and flagged
barrier convention follow the MTKUT windowed capture format. All handles are
inert integer tokens. Unknown packet layouts are rejected at their boundary.
"""

import json
import os
import struct
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path


OPCODES = json.loads(Path(__file__).with_name("native").joinpath("opcodes.json").read_text())
OPCODES.update(
    vkCreateXcbSurfaceKHR=0x040000A4,
    ImageRequirements=0x04020001,
    BufferRequirements=0x04020002,
    MappedWrite=0x04020003,
)
_NAMES = {op: name for name, op in OPCODES.items()}
_SETUP = 0x10000
_EXTERNAL = (1 << 64) - 1
_SCALARS = {fmt: struct.Struct("<" + fmt) for fmt in ("I", "i", "Q", "f", "16s")}
_DESCRIPTOR_TYPES = {
    "pImageInfo": (0, 1, 2, 3, 10),
    "pBufferInfo": (6, 7, 8, 9),
    "pTexelBufferView": (4, 5),
}

# Limit the accepted ABI to calls with known wire conventions. In particular,
# a number of Vulkan queries have nonstandard output records.
_SUPPORTED = frozenset("""
    vkAcquireNextImageKHR vkAllocateCommandBuffers vkAllocateDescriptorSets vkAllocateMemory
    vkBeginCommandBuffer vkBindBufferMemory vkBindImageMemory vkCmdBeginRenderPass
    vkCmdBindDescriptorSets vkCmdBindIndexBuffer vkCmdBindPipeline vkCmdBindVertexBuffers
    vkCmdCopyBuffer vkCmdCopyBufferToImage vkCmdDispatch vkCmdDraw vkCmdDrawIndexed
    vkCmdEndRenderPass vkCmdFillBuffer vkCmdNextSubpass vkCmdPipelineBarrier vkCmdPushConstants
    vkCmdSetScissor vkCmdSetViewport vkCmdUpdateBuffer vkCreateBuffer vkCreateCommandPool
    vkCreateComputePipelines vkCreateDescriptorPool vkCreateDescriptorSetLayout vkCreateDevice
    vkCreateFence vkCreateFramebuffer vkCreateGraphicsPipelines vkCreateImage vkCreateImageView
    vkCreatePipelineCache vkCreatePipelineLayout vkCreateRenderPass vkCreateSampler
    vkCreateSemaphore vkCreateShaderModule vkCreateSwapchainKHR vkDestroyBuffer
    vkDestroyCommandPool vkDestroyShaderModule vkEndCommandBuffer vkFreeMemory
    vkGetDeviceQueue vkGetSwapchainImagesKHR vkMapMemory vkQueueBeginDebugUtilsLabelEXT
    vkQueueEndDebugUtilsLabelEXT vkQueuePresentKHR vkQueueSubmit vkQueueWaitIdle
    vkResetCommandBuffer vkResetFences vkSetDebugUtilsObjectNameEXT vkUnmapMemory
    vkUpdateDescriptorSets vkWaitForFences
""".split())


def registry_path():
    """Use the same registry search order as the native player build."""
    if explicit := os.getenv("VK_XML"):
        return Path(explicit).expanduser().absolute()
    if sdk := os.getenv("VULKAN_SDK"):
        candidate = Path(sdk).expanduser().absolute() / "share/vulkan/registry/vk.xml"
        if candidate.is_file():
            return candidate
    return Path("/usr/share/vulkan/registry/vk.xml")


@lru_cache(maxsize=1)
def _registry(path):
    try:
        return _layouts(ET.parse(path))
    except (OSError, ET.ParseError, LookupError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError(
            f"cannot load Vulkan registry {path} for windowed snapshots "
            f"(set VK_XML to the matching vk.xml): {exc}"
        ) from exc


def _layouts(root):
    types = {t.get("name") or t.findtext("name"): t for t in root.findall("types/type")}
    commands = {c.findtext("proto/name"): c for c in root.findall("commands/command")}
    tags = {
        e.get("name"): int(e.get("value"))
        for e in root.findall("enums[@name='VkStructureType']/enum[@value]")
    }
    for ext in root.findall("extensions/extension"):
        for e in ext.findall("require/enum[@extends='VkStructureType'][@offset]"):
            number = int(e.get("extnumber", ext.get("number")))
            tags[e.get("name")] = 1_000_000_000 + (number - 1) * 1000 + int(e.get("offset"))

    scalar = {
        "uint32_t": "I", "int32_t": "i", "uint64_t": "Q", "size_t": "Q",
        "float": "f", "VkClearValue": "16s", "VkResult": "i", "void": "v", "char": "B",
    }

    def wire(t):
        if t in scalar:
            return scalar[t]
        node = types[t]
        category = node.get("category")
        if category == "handle":
            return "Q"
        if category == "enum":
            return "I"
        if category in ("basetype", "bitmask"):
            return wire(node.findtext("type"))
        if category == "struct" and t != "VkAllocationCallbacks" and t not in structs:
            members = layout(node)
            structs[t] = members
            tag = node.find("member").get("values")
            if tag:
                stypes[t] = tags[tag]
        return t

    def layout(node):
        result = []
        for m in node:
            if m.tag not in ("param", "member") or "vulkan" not in m.get("api", "vulkan").split(","):
                continue
            name, t = m.findtext("name"), m.findtext("type")
            decl = (m.text or "") + (m.find("type").tail or "")
            size = m.get("len", "").split(",")[0]
            mode = ""
            if name == "pNext":
                mode = "chain"
            elif t == "VkAllocationCallbacks":
                mode = "null"
            elif "*" in decl:
                if m.tag == "param" and "const" not in decl:
                    mode = "out"
                elif t == "char":
                    mode = "strings" if decl.count("*") == 2 else "string"
                else:
                    mode = "blob" if t == "void" else "ptr"
                if name == "pCode":
                    size = "words"
                elif name == "pSampleMask":
                    size = "1"
            elif "[" in (m.find("name").tail or ""):
                mode = "fixed"
                size = m.find("name").tail.split("[")[1].split("]")[0]
            result.append((name, wire(t), mode, size))
        return tuple(result)

    structs, stypes = {}, {}
    calls = {}
    for name in _SUPPORTED:
        c = commands[name]
        calls[name] = (layout(c), wire(c.findtext("proto/type")))
    return calls, structs, stypes


class Decoder:
    """Iterate complete packets after the window, instance and device manifest.

    The offset yielded by calls() and the following self.pos bound each packet
    in the concatenated calls payload. Subclasses can observe self.pos at entry
    to field() to locate specific arguments without searching payload bytes.
    """

    def __init__(self, stream):
        self.stream = stream
        self.pos = 0
        self.setup_barrier = False
        self.initialization_barriers = 0
        self.external = False
        self.xcb_extension = None
        self._prefix()

    def take(self, size):
        pos = self.pos
        if not 0 <= size <= len(self.stream) - pos:
            raise ValueError(f"truncated snapshot at {pos}")
        self.pos += size
        return pos

    def scalar(self, fmt):
        codec = _SCALARS[fmt]
        return codec.unpack_from(self.stream, self.take(codec.size))[0]

    def _read(self, fmt):
        codec = struct.Struct("<" + fmt)
        return codec.unpack_from(self.stream, self.take(codec.size))

    def _expect(self, fmt, *values):
        if self._read(fmt) != values:
            raise ValueError(f"unexpected snapshot field ending at {self.pos}")

    def _text(self):
        n = self.scalar("Q")
        if n > 1 << 20:
            raise ValueError("oversized snapshot string")
        start = self.take((n + 3) & ~3)
        return self.stream[start:start + n].rstrip(b"\0").decode("utf-8", "replace")

    def _prefix(self):
        self._expect("III", 5, 1, 0x30006)
        self.display = self.scalar("Q")
        self._expect("I", 0x30007)
        self.window, owner, _, _, self.width, self.height = self._read("QQiiII")
        if not (self.display == owner and owner and self.window and self.width and self.height):
            raise ValueError("invalid snapshot window")
        self._expect("II", 0x04030007, 0)
        self.instance_offset = self.pos
        self._expect("I", OPCODES["vkCreateInstance"] | _SETUP)
        token, tag, chain = self._read("QIQ")
        if not token or tag != 1:
            raise ValueError("invalid snapshot instance")
        if chain:
            self._expect("I", 47)
        _, app = self._read("IQ")
        if app:
            self._expect("IQ", 0, 0)
            for _ in range(2):
                if self.scalar("Q"):
                    self._text()
                self.take(4)
            self.take(4)
        for group in ("layer", "extension"):
            n, ptr = self._read("IQ")
            if n > 1024 or (n and not ptr):
                raise ValueError("invalid snapshot instance name count")
            if ptr:
                self._expect("Q", n)
                for _ in range(n):
                    if not self.scalar("Q"):
                        raise ValueError(f"null instance {group} name")
                    start = self.pos
                    name = self._text()
                    if group == "extension" and name == "VK_KHR_xcb_surface":
                        if self.xcb_extension is not None:
                            raise ValueError("duplicate XCB instance extension")
                        # Preserve the pointer token when replacing the padded
                        # name. An identical application or layer name is inert.
                        self.xcb_extension = (start, self.pos)
        allocator, ptr, result, self.instance = self._read("QQiQ")
        if allocator or not ptr or result or not self.instance:
            raise ValueError("invalid vkCreateInstance result")

        self.manifest_offset = self.pos
        self._expect("IQQ", 0x04030000, self.instance, 1)
        self.physical = self.scalar("Q")
        # Encoded sizes include the counts of fixed-size arrays.
        for tag, stype, size in ((122, 1000059001, 868), (123, 1000059006, 472),
                                 (125, 1000059000, 220)):
            self._expect("IIQ", tag, stype, 0)
            self.take(size)
        self._expect("I", 124)
        n = self.scalar("Q")
        if not 1 <= n <= 4096:
            raise ValueError("invalid queue family count")
        for _ in range(n):
            self._expect("IQ", 1000059005, 0)
            self.take(24)
        self._expect("I", 104)
        n = self.scalar("Q")
        if n > 4096:
            raise ValueError("invalid extension count")
        for _ in range(n):
            self._expect("Q", 256)
            self.take(260)
        self._expect("I", 0)
        self.start = self.pos
        self._expect("IQ", OPCODES["vkCreateDevice"] | _SETUP, self.physical)
        token, stype = self._read("QI")
        if not self.physical or not token or stype != 3:
            raise ValueError("invalid snapshot device")
        self.pos = self.start

    def _value(self, typ, depth):
        if typ in _SCALARS:
            return self.scalar(typ)
        return self.fields(typ, self.structs[typ], depth + 1)[0]

    def field(self, f, args, depth):
        name, typ, mode, size = f
        if mode not in ("", "out", "fixed") and not self.scalar("Q"):
            return None
        if mode == "null":
            raise ValueError("custom allocator")
        if mode == "chain":
            # The loader's VkLayerDeviceCreateInfo is serialized as a tag only.
            if self.opcode != OPCODES["vkCreateDevice"] or depth != 1 or self.scalar("I") != 48:
                raise ValueError("unsupported pNext")
            return None
        if mode == "string":
            return self._text()
        if name == "ppData":
            return self.scalar("Q")
        if not size:
            return self._value(typ, depth)
        n = self.scalar("Q")
        if mode == "blob" and n == _EXTERNAL:
            self.external = True
            return None
        if size == "words":
            if not n or n * 4 != args["codeSize"] or n > 4 << 20:
                raise ValueError("invalid shader length")
            self.take(n * 4)
            return None
        if size.isdecimal():
            count = int(size)
        else:
            count = args
            for key in size.split("->"):
                count = count[key]
        # Ignored pointer arguments can still have a token and a zero count.
        if (name == "pQueueFamilyIndices" and not n
                and not args.get("sharingMode", args.get("imageSharingMode"))):
            count = 0
        if (size == "descriptorCount" and name in _DESCRIPTOR_TYPES
                and args["descriptorType"] not in _DESCRIPTOR_TYPES[name]):
            count = 0
        if n != count:
            raise ValueError(f"invalid {name} count ({n}, expected {count})")
        if mode == "blob":
            self.take((n + 3) & ~3)
            return None
        self.budget -= n
        if self.budget < 0 or n > 262144:
            raise ValueError("oversized snapshot array")
        if mode == "strings":
            return [self._text() if self.scalar("Q") else None for _ in range(n)]
        return [self._value(typ, depth) for _ in range(n)]

    def fields(self, name, layout, depth, result_type="v"):
        self.budget -= len(layout)
        if self.budget < 0 or depth > 32:
            raise ValueError("excessive snapshot structure")
        # Output pointers appear among the inputs. Their non-null values
        # follow the return code, in declaration order.
        args, outputs = {}, []
        for f in layout:
            key = f[0]
            if f[2] == "out":
                if self.scalar("Q"):
                    outputs.append(f)
                else:
                    args[key] = None
                continue
            args[key] = self.field(f, args, depth)
            if key == "sType" and args[key] != self.stypes[name]:
                # Setup uploads use the image tag for some buffer barriers.
                if name != "VkBufferMemoryBarrier" or not self.setup_barrier or args[key] != 45:
                    raise ValueError(f"invalid {name} tag {args[key]}")
                self.initialization_barriers += 1
        result = self.scalar(result_type) if result_type != "v" else None
        for f in outputs:
            args[f[0]] = self.field(f, args, depth)
        return args, result

    def _packet(self, name):
        if name == "MappedWrite":
            pointer, offset, size = self._read("QQQ")
            self.external = size == _EXTERNAL
            if not self.external:
                self.take((size + 3) & ~3)
            return dict(pointer=pointer, offset=offset, size=size, external=self.external), None
        if name in ("BufferRequirements", "ImageRequirements"):
            device, resource = self._read("QQ")
            self._expect("IIQ", 127, 1000146003, 0)
            self.take(20)
            extra = self.scalar("I")
            if extra == 128:
                n = self.scalar("Q")
                if not 1 <= n <= 4096:
                    raise ValueError("invalid sparse requirement count")
                self.take(n * 60)
                self._expect("I", 0)
            elif extra:
                raise ValueError("unsupported memory requirements")
            return dict(device=device, resource=resource), None
        if name == "vkCreateXcbSurfaceKHR":
            inst, ptr, tag, chain, flags, conn, win = self._read("QQIQIQI")
            alloc, out, result, surface = self._read("QQiQ")
            if (
                inst != self.instance or not ptr or tag != 1000005000 or chain or flags
                or conn != self.display or win != (self.window & 0xFFFFFFFF)
                or alloc or not out or result or not surface
            ):
                raise ValueError("invalid XCB surface")
            return dict(instance=inst, pSurface=surface), result
        if name not in self.commands:
            raise ValueError("unsupported command")
        layout, ret = self.commands[name]
        args, result = self.fields(name, layout, 0, ret)
        if name in ("vkCreateBuffer", "vkAllocateMemory"):
            self.take(8)
        elif name == "vkCreateSwapchainKHR":
            args["imageCount"] = self.scalar("I")
        return args, result

    def calls(self):
        self.commands, self.structs, self.stypes = _registry(registry_path())
        while self.pos < len(self.stream):
            start = self.pos
            self.wire_opcode = self.scalar("I")
            self.opcode = self.wire_opcode & ~_SETUP
            self.external = False
            self.budget = 524288
            name = _NAMES.get(self.opcode, hex(self.opcode))
            self.setup_barrier = (
                self.wire_opcode == (OPCODES["vkCmdPipelineBarrier"] | _SETUP)
                and self.pos + 8 <= len(self.stream)
                and struct.unpack_from("<Q", self.stream, self.pos)[0] >= (1 << 64) - 65536
            )
            try:
                args, result = self._packet(name)
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(
                    f"unsupported snapshot {name} at {start} (offset {self.pos}): {exc}"
                ) from exc
            yield start, name, args, result
