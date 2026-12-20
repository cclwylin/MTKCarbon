"""Optional serialization of a zero-geometry BLAS using one empty triangle geometry.

Only for raw MTK events from dEQP ray_query on the tested lavapipe build.
This changes the API representation and must stay out of fidelity controls.
"""

from struct import pack, pack_into, unpack_from


def normalize(raw):
    """Return new events, number of normalized builds. Reject unknown layouts."""
    if len(raw) > 64 << 20:
        raise ValueError("oversized ray-query input")
    events = bytearray(raw)

    def check(ok):
        if not ok:
            raise ValueError("unsupported zero-geometry build or allocation")

    def u(pos):
        return unpack_from("<I", events, pos)[0]

    def q(pos):
        return unpack_from("<Q", events, pos)[0]

    def previous(op, end):
        pos = events.rfind(pack("<I", op), max(0, end - 8192), end)
        check(pos >= 0 and pos % 4 == 0)
        return pos

    pos = -1
    count = 0
    while (pos := events.find(pack("<I", 0x04000195), pos + 1)) >= 0:
        # One vkCmdBuildAccelerationStructuresKHR info. Match both explicit
        # empty array tokens and require a bottom-level build (no update).
        if pos % 4 or pos + 140 > len(events) or u(pos + 32) != 1000150000 or u(pos + 72):
            continue
        check(u(pos + 12) == q(pos + 24) == 1 and q(pos + 16) and not q(pos + 36))
        check(u(pos + 44) == 1 and not q(pos + 48) and not q(pos + 56) and not q(pos + 92))
        check(q(pos + 108) and q(pos + 116) == 1)
        check(q(pos + 76) and not q(pos + 84) and q(pos + 124) and not q(pos + 132))

        # Verify sparse storage and a complete page of already bound memory.
        # The observed Lavapipe sizes for zero geometries / one zero-primitive
        # triangle geometry are 96 / 192 bytes. Both fit the same 4 KiB page.
        create = previous(0x0400019F, pos)
        bind = previous(0x04000022, create)
        alloc = previous(0x24000015, bind)
        buf = previous(0x24000032, alloc)
        check(q(create + 92) == q(pos + 64) and u(create + 60) == 1)
        check(q(create + 44) == 0 and q(create + 52) == q(buf + 36) == 96)
        check(q(buf + 84) == q(create + 36) == q(bind + 76) == q(buf + 112))
        check(u(buf + 32) == 1 and u(buf + 44) == 0x120000 and u(buf + 100) == 0x04020002)
        check(q(buf + 136) == q(alloc + 52) == q(bind + 112) == 4096)
        check(q(alloc + 84) == q(bind + 120) and not q(bind + 104) and not q(bind + 128))
        check(u(bind + 84) == q(bind + 96) == 1 and not u(bind + 184))

        # dEQP already allocates and queries build input and scratch buffers,
        # even for geometryCount=0. Use the input's real address, no new data.
        vertex = previous(0x24000032, pos)
        check(vertex > create and q(vertex + 84) == q(pos - 64))
        check(u(vertex + 44) == 0xA0000 and q(vertex + 36) >= 12)
        check(u(pos - 48) == u(pos - 96) == 0x04000176 and q(pos - 8) == q(pos + 100))
        address = q(pos - 56)
        check(address and address % 4 == 0)

        # VkAccelerationStructureGeometryKHR, triangles R32G32B32_SFLOAT,
        # index type NONE, no transform, zero VkAccelerationStructureBuildRangeInfoKHR.
        geometry = pack("<IQIIQIQQIIQQI", 1000150006, 0, 0, 1000150005, 0,
                        106, address, 12, 0, 1000165000, 0, 0, 0)
        pack_into("<Q", events, buf + 36, 192)
        pack_into("<Q", events, create + 52, 192)
        pack_into("<I", events, pos + 72, 1)
        pack_into("<Q", events, pos + 84, 1)
        pack_into("<Q", events, pos + 132, 1)
        events[pos + 140:pos + 140] = bytes(16)
        events[pos + 92:pos + 92] = geometry
        pos += 140 + 16 + len(geometry) - 1
        count += 1
        if count > 4096:
            raise ValueError("too many empty BLAS builds")
    return events, count
