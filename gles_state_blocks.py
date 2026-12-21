"""GLES 3.1 negative active-resource queries and the positive uniform boundary control."""

import ctypes as C
import struct

INVALID = 0xFFFFFFFF
LABEL = b"Block.blockVar"
PROBES = {
    0x36: "get_active_attrib",
    0x37: "get_active_uniform",
    0xB1: "get_active_uniform_block_name",
    0xB2: "get_active_uniform_blockiv",
    0xB3: "get_active_uniformsiv",
    0xC4: "get_uniform_indices",
}


def expected_error(op, index, arg, indices, kind):
    """Only admit the probe's narrow set of index, pname and buffer-size errors."""
    if op == 0xC4:
        if index == 1 and not arg and kind != "program":
            return 0x502 if kind == "shader" else 0x501
    elif op == 0xB3:
        if kind != "program" and indices == (1,) and arg == 0x8A37:
            return 0x502 if kind == "shader" else 0x501
        if kind == "program":
            if indices == (1,) and arg == INVALID:
                return 0x500
            if arg == 0x8A37 and indices in ((1, 3, 1), (1, 4, 1), (1, 5, 1)):
                return 0 if indices[1] == 3 else 0x501
    elif kind != "program":
        if (index, arg) == {0x36: (0, 32), 0x37: (0, 0), 0xB1: (1, 0x8A3F), 0xB2: (0, 0x8A3F)}[op]:
            return 0x502 if kind == "shader" else 0x501
    elif op == 0xB2 and index == 0 and arg == INVALID:
        return 0x500
    elif (index, arg) == {0x36: (1, 32), 0x37: (4, 0), 0xB1: (1, 128), 0xB2: (1, 0x8A3F)}[op]:
        return 0x501
    elif op in (0x36, 0x37) and not index and arg == INVALID:
        return 0x501
    raise ValueError("unexpected GLES active resource arguments")


def active_query_packet(log, offset, mode, token):
    if offset + 44 > len(log):
        raise ValueError("short GLES active resource probe")
    tag, op, key, index, arg, first, middle, last, value, marker, error = struct.unpack_from("<11I", log, offset)
    if tag != 0x11F or op not in PROBES or PROBES[op] != mode or not key or marker != 0x10A:
        raise ValueError("invalid GLES active resource probe")
    indices = (first, middle, last)[:index] if op == 0xB3 else ()
    if (op == 0xB3 and index not in (1, 3)) or any((first, middle, last)[len(indices):]):
        raise ValueError("invalid GLES active resource indices")
    kind = "invalid" if key == INVALID else "shader" if error == 0x502 else "program"
    if error != expected_error(op, index, arg, indices, kind) or (value != (0 if error else 0x8B52)):
        raise ValueError("invalid GLES active resource result")
    raw = struct.pack("<III", 0x02000000 | op, key, index)
    if op == 0xB3:
        raw += struct.pack("<QQ", token, index) + struct.pack(f"<{index}I", *indices)
        raw += struct.pack("<IQ", arg, token)
    elif op == 0xC4:
        raw += struct.pack("<4Q16sQ", token, 1, token, len(LABEL), LABEL, token)
    else:
        count = {0x36: 4, 0x37: 4, 0xB1: 2, 0xB2: 1}[op]
        raw += struct.pack("<I", arg) + struct.pack("<Q", 0 if op == 0x37 else token) * count
    raw += struct.pack("<QI", 1, error) if error else struct.pack("<QQI", 0, 1, value)
    return raw + struct.pack("<IQI", 0x0200003C, 0, error), offset + 44


def rejected_active_query(player, op):
    """Leave successful query packets to the normal parser."""
    s, c = player.s, player.ctx
    start = s.pos
    key, index = s.get("II")
    indices = ()
    if op == 0xB3:
        token = s.get("Q")
        if not token or index not in (1, 3) or s.get("Q") != index:
            s.pos = start
            return False
        indices = struct.unpack(f"<{index}I", s.take(index * 4))
        arg, out = s.get("IQ")
    elif op == 0xC4:
        # Do not consume external payloads when looking ahead in a normal query.
        if (not s.get("Q") or index != 1 or s.get("Q") != 1 or not s.get("Q")
                or s.get("Q") != len(LABEL)):
            s.pos = start
            return False
        label = s.take((len(LABEL) + 3) & ~3)[:len(LABEL)]
        arg, out = 0, s.get("Q")
    else:
        arg = s.get()
        outputs = [s.get("Q") for _ in range({0x36: 4, 0x37: 4, 0xB1: 2, 0xB2: 1}[op])]
        out = not any(outputs) if op == 0x37 else all(outputs)
    errors = s.get("Q")
    if not errors:
        s.pos = start
        return False
    if errors != 1 or not out or (op == 0xC4 and label != LABEL):
        raise ValueError("invalid active resource error packet")
    if key == INVALID and key not in c.objects:
        obj, kind = key, "invalid"
    elif key and key in c.objects:
        obj = c.objects[key]
        shader = c.fn("glIsShader", "u", C.c_ubyte)(obj)
        program = c.fn("glIsProgram", "u", C.c_ubyte)(obj)
        if bool(shader) == bool(program):
            raise ValueError("missing active resource object")
        kind = "shader" if shader else "program"
    else:
        raise ValueError("unknown active resource object")
    expected = expected_error(op, index, arg, indices, kind)
    if not expected:
        raise ValueError("error on valid active resource query")
    if kind == "program":
        param, count = {0x36: (0x8B89, 1), 0x37: (0x8B86, 4), 0xB3: (0x8B86, 4)}.get(op, (0x8A36, 1))
        active = C.c_int()
        c.fn("glGetProgramiv", "uup")(obj, param, C.byref(active))
        if active.value != count:
            raise ValueError("unexpected active resource count")
    length = C.c_int()
    if op == 0x36:
        name, fmt = "glGetActiveAttrib", "uuipppp"
        args = (obj, index, C.c_int(arg).value, C.byref(length), C.byref(C.c_int()),
                C.byref(C.c_uint()), C.create_string_buffer(32))
    elif op == 0x37:
        name, fmt = "glGetActiveUniform", "uuipppp"
        args = (obj, index, C.c_int(arg).value, None, None, None, None)
    elif op == 0xB1:
        name, fmt = "glGetActiveUniformBlockName", "uuipp"
        args = (obj, index, arg, C.byref(length), C.create_string_buffer(arg))
    elif op == 0xB2:
        name, fmt, args = "glGetActiveUniformBlockiv", "uuup", (obj, index, arg, C.byref(length))
    elif op == 0xB3:
        name, fmt = "glGetActiveUniformsiv", "uipup"
        args = (obj, index, (C.c_uint * index)(*indices), arg, (C.c_int * index)())
    else:
        name, fmt = "glGetUniformIndices", "uipp"
        args = (obj, index, (C.c_char_p * 1)(label), C.byref(C.c_uint()))
    player.probe_error_query(name, fmt, args, expected)
    return True
