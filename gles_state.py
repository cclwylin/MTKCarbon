"""GLES negative state probes. Only replay rejected calls with a checked argument layout."""

import ctypes as C
import struct


# op -> (dEQP suffix, core entry point, scalar arguments, output or return type).
# A rejected getter has an output pointer but *no* encoded result array.
STATE_CALLS = {
    0x26: ("disable", "glDisable", 1, ""),
    0x2A: ("enable", "glEnable", 1, ""),
    0x3A: ("get_booleanv", "glGetBooleanv", 1, "out"),
    0x3D: ("get_floatv", "glGetFloatv", 1, "out"),
    0x3F: ("get_integerv", "glGetIntegerv", 1, "out"),
    0xB8: ("get_integer64v", "glGetInteger64v", 1, "out"),
    0xB9: ("get_integeri_v", "glGetIntegeri_v", 2, "out"),
    0x102: ("get_booleani_v", "glGetBooleani_v", 2, "out"),
    0xB7: ("get_integer64i_v", "glGetInteger64i_v", 2, "out"),
    0x47: ("get_string", "glGetString", 1, "string"),
    0xC0: ("get_stringi", "glGetStringi", 2, "string"),
    0x48: ("get_tex_parameterfv", "glGetTexParameterfv", 2, "out"),
    0x49: ("get_tex_parameteriv", "glGetTexParameteriv", 2, "out"),
    0x215: ("get_tex_parameteriiv", "glGetTexParameterIiv", 2, "out"),
    0x216: ("get_tex_parameteriuiv", "glGetTexParameterIuiv", 2, "out"),
    0x3B: ("get_buffer_parameteriv", "glGetBufferParameteriv", 2, "out"),
    0xB4: ("get_buffer_parameteri64v", "glGetBufferParameteri64v", 2, "out"),
    0x30F: ("get_buffer_pointerv", "glGetBufferPointerv", 2, "out"),
    0x42: ("get_renderbuffer_parameteriv", "glGetRenderbufferParameteriv", 2, "out"),
    0x52: ("is_enabled", "glIsEnabled", 1, "bool"),
    0x50: ("hint", "glHint", 2, ""),
    0x144: ("disablei", "glDisablei", 2, ""),
    0x148: ("enablei", "glEnablei", 2, ""),
    0x156: ("is_enabledi", "glIsEnabledi", 2, "bool"),
}
# Limit queried by the application immediately before testing one-past-end.
INDEX_LIMITS = {
    0xB9: {0x8A28: 0x8A2F, 0x90D3: 0x90DD},
    0x102: {0x8A28: 0x8A2F},
    0xB7: {0x8A29: 0x8A2F, 0x90D4: 0x90DD, 0x90D5: 0x90DD},
    0xC0: {0x1F03: 0x821D},
}
OBJECT_QUERIES = {
    # target, pname, binding
    0x3B: (0x8892, 0x8764, 0x8894),
    0xB4: (0x8892, 0x8764, 0x8894),
    0x30F: (0x8892, 0x88BD, 0x8894),
    0x42: (0x8D41, 0x8D42, 0x8CA7),
}
INVALID = 0xFFFFFFFF


def state_error(op, a, b, limit):
    """Return the only supported error, never infer one from the packet's error field."""
    if op in INDEX_LIMITS:
        if a == INVALID and not b:
            return 0x500
        if a in INDEX_LIMITS[op] and 0 < limit == b < 1 << 31:
            return 0x501
    elif op in OBJECT_QUERIES:
        target, pname, _ = OBJECT_QUERIES[op]
        if (a, b) in ((INVALID, pname), (target, INVALID), (INVALID, INVALID)):
            return 0x500
        if (a, b) == (target, pname) and not limit:
            return 0x502
    elif op in (0x48, 0x49, 0x215, 0x216):
        if (a, b) in ((INVALID, 0x2800), (0xDE1, INVALID), (INVALID, INVALID)):
            return 0x500
    elif op == 0x50:
        if (a, b) in ((0x8192, INVALID), (INVALID, 0x1101), (INVALID, INVALID)):
            return 0x500
    elif op in (0x144, 0x148, 0x156):
        if (a, b) == (0xBE2, INVALID):
            return 0x501
        if (op == 0x156 and a in (INVALID, 4) and b == 1) or (op != 0x156 and a == b == INVALID):
            return 0x500
    elif op in STATE_CALLS and not b and (a == INVALID or (op == 0x52 and a == 4)):
        return 0x500
    return None


def state_probe_packet(log, offset, probe, token):
    if offset + 28 > len(log):
        raise ValueError("short GLES state probe")
    tag, op, a, b, limit, marker, error = struct.unpack_from("<7I", log, offset)
    if (tag != 0x11C or op not in STATE_CALLS or STATE_CALLS[op][0] != probe
            or marker != 0x10A or error != state_error(op, a, b, limit)):
        raise ValueError("unexpected GLES state probe or error")
    _, _, count, output = STATE_CALLS[op]
    packet = struct.pack("<II", 0x02000000 | op, a)
    if count == 2:
        packet += struct.pack("<I", b)
    if output == "out":
        packet += struct.pack("<Q", token)
    packet += struct.pack("<QI", 1, error)
    if output in ("string", "bool"):
        packet += bytes(8 if output == "string" else 4)
    return packet + struct.pack("<IQI", 0x0200003C, 0, error), offset + 28


def replay_state_error(player, op):
    """Leave successful packets on the existing path. Never pass recorded addresses to GL."""
    s, c = player.s, player.ctx
    _, name, count, output = STATE_CALLS[op]
    start = s.pos
    a = s.get()
    b = s.get() if count == 2 else 0
    pointer = s.get("Q") if output == "out" else None
    errors = s.get("Q")
    if not errors:
        s.pos = start
        return False
    if errors != 1 or pointer == 0:
        raise ValueError(f"invalid {name} error packet")
    recorded = s.get()
    if (output == "string" and s.get("Q")) or (output == "bool" and s.get()):
        raise ValueError(f"unexpected {name} return value")
    if s.data[s.pos:s.pos + 16] != struct.pack("<IQI", 0x0200003C, 0, recorded):
        raise ValueError(f"inconsistent {name} error query")
    limit = 0
    if op in INDEX_LIMITS and a in INDEX_LIMITS[op]:
        limit = c.binding(INDEX_LIMITS[op][a])
        if op == 0xC0 and limit != b:
            # PVR can filter extensions. Translate only the first invalid
            # index proved by the immediately preceding GL_NUM_EXTENSIONS.
            if start < 40:
                raise ValueError("missing recorded extension count")
            query, key, out, err, n, value = struct.unpack_from("<IIQQQI", s.data, start - 40)
            if not out or not b or (query, key, err, n, value) != (0x0200003F, 0x821D, 0, 1, b):
                raise ValueError("inconsistent recorded extension count")
            b = limit
    elif op in OBJECT_QUERIES and (a, b) == OBJECT_QUERIES[op][:2]:
        limit = c.binding(OBJECT_QUERIES[op][2])
    expected = state_error(op, a, b, limit)
    if not expected or recorded != expected:
        raise ValueError(f"unexpected {name} probe error")
    fmt, args = "u" * count, (a, b)[:count]
    if output == "out":
        fmt += "p"
        args += (C.byref((C.c_uint64 * 4)()),)
    result = {"bool": C.c_ubyte, "string": C.c_void_p}.get(output)
    player.buffer_probe_error(name, fmt, args, expected, result)
    return True
