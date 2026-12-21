"""Linux x86-64 EGL pbuffer graphics and ES 3.1 compute recorder for Carbon 0.17.

Capture effective clears, supported draws and state from one live context.
Normalize the EGL setup to one context. Each full readback becomes an explicit
pbuffer swap for the PowerVR player's frame controls. Mapped inputs are saved on
unmap. Results only go in the optional live output.
"""

import ctypes as C
import os
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from gles_play import (
    RENDERBUFFER_QUERIES, UNIFORM_QUERIES, uniform_query_error,
    DRAW_APIS, RASTER_OPS, SCALAR, TEXTURE_BUFFER_FORMATS, TEXTURE_BUFFER_QUERIES,
    TEXTURE_PARAMETERS, TEXTURE_QUERY_VALUES, attrib_format_result, direct_draw_probe_error,
    raster_error, shader_state_error, state_query_error, sync_probe_error, texture_parameter_error,
    vertex_query_error,
)
from gles_state import state_probe_packet
from gles_state_blocks import active_query_packet
from writer import field, pack

LAYER = Path(__file__).resolve().parent / "native/libgles.so"
DISPLAY, CONFIG, SURFACE, CONTEXT = 1, 2, 3, 4
PTR = 0x10000
OK = 0x3000


def environment(proxy, rgba=None):
    """Forward EGL calls to the host even when clients open libEGL by name."""
    if not LAYER.is_file():
        raise ValueError("build native/libgles.so first")
    host = C.CDLL("libEGL.so.1")
    info = (C.c_void_p * 4)()
    if not C.CDLL(None).dladdr(host.eglGetDisplay, C.byref(info)):
        raise ValueError("cannot identify the host EGL library")
    path = Path(os.fsdecode(C.string_at(info[0]))).resolve(strict=True)
    if path == LAYER:
        raise ValueError("recursive GLES recorder")
    proxy = Path(proxy).absolute()
    proxy.mkdir()
    for name in ("libEGL.so.1", "libEGL.so"):
        (proxy / name).symlink_to(LAYER)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MTK_GLES_")}
    env.update(
        MTK_GLES_EGL=str(path),
        LD_PRELOAD=str(LAYER),
        LD_LIBRARY_PATH=os.pathsep.join(filter(None, [str(proxy), env.get("LD_LIBRARY_PATH")])),
    )
    env.setdefault("EGL_PLATFORM", "surfaceless")
    if os.environ.get("MTK_GLES_TF"):
        env["MTK_GLES_TF"] = os.environ["MTK_GLES_TF"]
    if os.environ.get("MTK_GLES_DEBUG_MAP"):
        env["MTK_GLES_DEBUG_MAP"] = os.environ["MTK_GLES_DEBUG_MAP"]
    if os.environ.get("MTK_GLES_TEXTURE_PROBE"):
        env["MTK_GLES_TEXTURE_PROBE"] = os.environ["MTK_GLES_TEXTURE_PROBE"]
    for probe in ("MTK_GLES_STATE_MAPS", "MTK_GLES_BUFFER_READ", "MTK_GLES_BLIT_PROBE",
                  "MTK_GLES_TEXPARAM_PROBE", "MTK_GLES_TEXTURE_QUERY", "MTK_GLES_ATTRIB_QUERY",
                  "MTK_GLES_COPY_PROBE", "MTK_GLES_MIPMAP_PROBE", "MTK_GLES_GEOMETRY_PROBE",
                  "MTK_GLES_RBO_QUERY",
                  "MTK_GLES_INDIRECT_PROBE", "MTK_GLES_SHADER_PROBE", "MTK_GLES_LOCATION_PROBE",
                  "MTK_GLES_UNIFORM_PROBE", "MTK_GLES_FEEDBACK_PROBE", "MTK_GLES_FRAGMENT_PROBE"):
        if os.environ.get(probe) == "1":
            env[probe] = "1"
    if os.environ.get("MTK_GLES_VERTEX_PROBE") in ("1", "2"):
        env["MTK_GLES_VERTEX_PROBE"] = os.environ["MTK_GLES_VERTEX_PROBE"]
    if os.environ.get("MTK_GLES_STATE_PROBE"):
        env["MTK_GLES_STATE_PROBE"] = os.environ["MTK_GLES_STATE_PROBE"]
    if "MTK_GLES_BUFFER_READ" in env:
        for key in ("MTK_GLES_BUFFER_UPLOAD", "MTK_GLES_BUFFER_USAGE"):
            if key in os.environ:
                env[key] = os.environ[key]
    if rgba and "MTK_GLES_RECTS" in os.environ:
        env["MTK_GLES_RECTS"] = os.environ["MTK_GLES_RECTS"]
    if rgba:
        env["MTK_GLES_RGBA"] = str(Path(rgba).absolute())
    return env


def metadata(compute=False):
    # Signed widths of pointer-sized and scalar ABI types for EGL (1) and ES (2).
    sizes = field(0, bytes.fromhex("0808f808fcf8fc04"))
    sizes += field(1, bytes.fromhex("fc040408080808080808080808f80808080808fcf8f808080808"))
    sizes += field(2, bytes.fromhex("01ff01fffe02fc04f808fcfcfcf80408f8f804fc"))
    info = field(2, b"0.17") + field(1, b"MTKCarbon")
    record = (
        field(1, info)
        + field(7, field(1, b"gles-compute" if compute else b"gles-graphics"))
        + field(6, field(1, pack("Q", 1)))
        + field(5, sizes)
    )
    return b"PVRT.SLE\xff\x00\x01\x00" + field(1, record + bytes(-len(record) % 4))


def egl(code, fmt, *args):
    return pack("I" + fmt, 0x01000000 + code, *args)


def attrs(values):
    return pack("QQ" + "I" * len(values), PTR, len(values), *values)


def setup(width, height, version, config):
    values = dict(struct.iter_unpack("<II", config))
    if any(values.get(k) != 8 for k in range(0x3021, 0x3025)):
        raise ValueError("expected RGBA8 EGL config")
    data = egl(12, "QIQ", 0, OK, DISPLAY)
    data += egl(15, "QQQII", DISPLAY, 0, 0, OK, 1)
    data += egl(28, "III", 0x30A0, OK, 1)
    data += egl(0, "Q", DISPLAY) + attrs(
        [
            0x3033,
            1,
            0x3040,
            4 if version == 2 else 64,
            0x3024,
            8,
            0x3023,
            8,
            0x3022,
            8,
            0x3021,
            8,
            0x3025,
            values.get(0x3025, 0),
            0x3026,
            values.get(0x3026, 0),
        ]
    )
    data += pack("QIQIIQQI", PTR, 1, PTR, OK, 1, 1, CONFIG, 1)
    data += egl(0x20004, "QQQ", DISPLAY, CONFIG, len(config) // 4) + config
    data += egl(3, "QQ", DISPLAY, CONFIG) + attrs([0x3057, width, 0x3056, height])
    data += pack("IQ", OK, SURFACE)
    data += egl(2, "QQQ", DISPLAY, CONFIG, 0) + attrs([0x3098, version]) + pack("IQ", OK, CONTEXT)
    data += egl(16, "QQQQII", DISPLAY, SURFACE, SURFACE, CONTEXT, OK, 1)
    return data


def texture_parameter_probe(payload, error):
    op, target, pname, bits = struct.unpack("<4I", payload)
    if op not in TEXTURE_PARAMETERS:
        raise ValueError("invalid GLES texture parameter opcode")
    value = struct.unpack_from("<" + TEXTURE_PARAMETERS[op][1], payload, 12)[0]
    if not error or error != texture_parameter_error(op, target, pname, value):
        raise ValueError("inconsistent GLES texture parameter error")
    packet = pack("III", 0x02000000 | op, target, pname)
    if op in (106, 108):
        return packet + pack("I", bits)
    # The recorder does not access a rejected border-color array or an
    # unknown target/pname. Only the wire format needs a full-sized array.
    count = 4 if pname == 0x1004 else 1
    if bits and (not target or not pname or count == 4):
        raise ValueError("unexpected GLES texture parameter data")
    return packet + pack("QQI", PTR, count, bits) + bytes(4 * (count - 1))


def texture_upload_probe(log, offset):
    """Serialize only a transfer followed by the application's matching error query."""
    if offset + 8 > len(log):
        raise ValueError("short GLES texture probe")
    op = struct.unpack_from("<I", log, offset + 4)[0]
    sizes = {0x16: 40, 0x9B: 40, 0x9C: 48, 0xDA: 44, 0xDD: 48,
             0x17: 32, 0x18: 32, 0x9E: 36, 0x21E: 20, 0x21F: 24, 0xDC: 24}
    if op not in sizes:
        raise ValueError("invalid GLES texture probe command")
    end = offset + 8 + sizes[op]
    if end + 8 > len(log):
        raise ValueError("short GLES texture probe")
    marker, error = struct.unpack_from("<II", log, end)
    # Only storage probes also include successful immutable allocations.
    allowed = (0x500, 0x501, 0x502)
    if op in (0x21E, 0x21F, 0xDC):
        allowed += (0,)
    elif op in (0x17, 0x18, 0x9E):
        allowed += (0x506,)
    if marker != 0x10A or error not in allowed:
        raise ValueError("unverified GLES texture probe error")
    packet = pack("I", 0x02000000 | op) + log[offset + 8:end]
    if op in (0x16, 0x9B, 0x9C, 0xDA, 0xDD):
        # Nonzero PBO offsets carry an explicit empty payload.
        if struct.unpack_from("<Q", log, end - 8)[0]:
            packet += pack("Q", 0)
    packet += pack("QI", 1, error) if error else pack("Q", 0)
    return packet + pack("IQI", 0x0200003C, 0, error), end + 8


def vertex_draw_probe_packet(log, offset):
    """Encode a rejected direct draw without fetching vertices or indices."""
    end = offset + 52
    if end > len(log):
        raise ValueError("truncated GLES direct draw probe")
    tag, op, mode, count, kind, instances, base, first, lo, hi, fbo, marker, error = struct.unpack_from(
        "<IIIiIiiiIIIII", log, offset)
    if tag != 0x119 or marker != 0x10A or op not in (40, 41, 0xA4, 0xA6, 0xA7, 0x309, 0x30A, 0x30B):
        raise ValueError("unexpected GLES direct draw probe")
    expected = direct_draw_probe_error(op, mode, count, kind or None, instances, base, first, lo, hi)
    if error != expected or fbo != int(error == 0x506):
        raise ValueError("inconsistent GLES direct draw error")
    packet = pack("II", 0x02000000 | op, mode)
    if op in (40, 0xA4):
        packet += pack("ii", first, count)
    else:
        if op in (0xA7, 0x30B):
            packet += pack("II", lo, hi)
        # The rejected call cannot consume its indices. Keep the 0.17 blob
        # length and alignment, but never copy unused application memory.
        size = max(count, 0) * (4 if kind == 0x1405 else 1)
        packet += pack("iIQQ", count, kind, PTR, size) + bytes((size + 3) & ~3)
    if op in (0xA4, 0xA6, 0x30A):
        packet += pack("i", instances)
    if base:
        packet += pack("i", base)
    return packet + pack("QQIIQI", 0, 1, error, 0x0200003C, 0, error), end


def indirect_draw_probe(payload, error):
    """Validate rejection without loading the command or any client pointers."""
    op, mode, kind, offset, bound, vao, capacity = struct.unpack("<IIIQIIi", payload)
    indexed = op == 0xFF
    if (op not in (0xFE, 0xFF) or (not indexed and kind) or bound not in (0, 1)
            or vao not in (0, 1) or capacity < 0 or (not bound and (capacity or offset != PTR))):
        raise ValueError("invalid GLES indirect draw probe")
    valid_mode = mode <= 6 or 10 <= mode <= 14
    valid_type = not indexed or kind in (0x1401, 0x1403, 0x1405)
    # Require exactly one reason to reject this draw. Test the offset against
    # the remaining capacity, without truncating or wrapping 32-bit inputs.
    reasons = []
    if not valid_mode:
        reasons.append(0x500)
    if not valid_type:
        reasons.append(0x500)
    if not vao:
        reasons.append(0x502)
    if not bound:
        reasons.append(0x502)
    if bound and offset % 4:
        reasons.append(0x501)
    if bound and offset > capacity - (20 if indexed else 16):
        reasons.append(0x502)
    if reasons != [error]:
        raise ValueError("inconsistent GLES indirect draw error")
    packet = pack("II", 0x02000000 | op, mode)
    if indexed:
        packet += pack("I", kind)
    return packet + pack("Q", offset)


SAMPLER_GET = (0xBE, 0xBF, 0x213, 0x214)
SAMPLER_SET = (0xD6, 0xD7, 0xD8, 0xD9, 0x217, 0x218)


def sampler_error_args(op, a, b, c, error):
    """Encode only the negative sampler probes with known pointer widths."""
    invalid = 0xFFFFFFFF
    if op in (0xAE, 0xA0):
        if a == invalid and b == int(op == 0xAE) and not c and error == 0x501:
            return pack("IQ", a, PTR if b else 0)
    elif op == 0x92:
        if a and b and not c and error in (0x501, 0x502):
            return pack("II", a, b)
    elif op in SAMPLER_GET:
        bad_name = (invalid, 0x2800) if op in (0xBE, 0xBF) else (0x1234, 0x1004)
        if not c and ((a, b) == bad_name and error == 0x502 or a and b == invalid and error == 0x500):
            return pack("IIQ", a, b, PTR)
    elif op in SAMPLER_SET:
        floating = op in (0xD6, 0xD7)
        integer_vector = op in (0x217, 0x218)
        if a == invalid:
            # Bad sampler names, including the floating -1000 LOD and wrap probes.
            if integer_vector:
                expected = (0x1004, 0)
            elif floating:
                expected = (0x813A if op == 0xD6 else 0x2802, 0xC47A0000)
            else:
                expected = (0x2802, 0x812F)
            valid = (b, c) == expected and error == 0x502
        else:
            minus_one = 0xBF800000 if floating else invalid
            valid = a and error == 0x500 and (
                (b == 0x8A48 and c == (0x1100 if op == 0x218 else minus_one))
                or (integer_vector and b == invalid and c == 0)
                or (not integer_vector and b == 0x2802 and c == minus_one)
                or (op == 0xD8 and b == 0x1004 and c == 0))
        if valid:
            if op in (0xD6, 0xD8):
                return pack("III", a, b, c)
            count = 4 if b == 0x1004 else 1
            return pack("IIQQ", a, b, PTR, count) + pack("I", c) * count
    raise ValueError("invalid GLES sampler probe arguments")


def feedback_error_args(op, a, b, c, error):
    """Serialize defined inputs only; rejected queries have no output payload."""
    invalid = 0xFFFFFFFF
    if op in (0xAF, 0xA2) and a == invalid and b == int(op == 0xAF) and not c and error == 0x501:
        return pack("IQ", a, PTR if b else 0)
    if op == 0xA2 and a == 2 and b and c and b != c and error == 0x502:
        return pack("IQQII", a, PTR, a, b, c)
    if op == 0x93 and b and not c and (a, error) in ((invalid, 0x500), (0x8E22, 0x502)):
        return pack("II", a, b)
    if op == 0x8F and not b and not c and (a, error) in ((invalid, 0x500), (0, 0x502), (4, 0x502)):
        return pack("I", a)
    if op in (0xA9, 0xD0, 0xD5) and not (a or b or c) and error == 0x502:
        return b""
    if op == 0xC2 and a and b in (0, 1) and c == 32 and error == 0x501:
        return pack("III4Q", a, b, c, PTR, PTR, PTR, PTR)
    if op == 0xDE and a:
        if error == 0x501 and ((b == invalid and c == 0x8C8C) or (5 <= b <= 0x7FFFFFFF and c == 0x8C8D)):
            return pack("IIQI", a, b, 0, c)
        if b == 1 and (c, error) in ((0, 0x500), (0x8C8C, 0x501), (0x8C8C, 0x502)):
            return pack("II4Q", a, b, PTR, 1, PTR, 11) + b"gl_Position\0" + pack("I", c)
    raise ValueError("invalid GLES transform feedback probe")


def shader_error_packet(op, a, b, c, error, binary=None):
    """Preserve a rejected call followed by the application's glGetError."""
    if op in (0xAE, 0xA0, 0x92, *SAMPLER_GET, *SAMPLER_SET):
        args = sampler_error_args(op, a, b, c, error)
    elif op in (0xAF, 0xA2, 0x93, 0x8F, 0xA9, 0xD0, 0xD5, 0xC2, 0xDE):
        args = feedback_error_args(op, a, b, c, error)
    elif op == 2 and a and b and ((not c and error in (0x501, 0x502)) or (c == 1 and error == 0x502)):
        name = b"gl_test" if c else b"test"
        args = pack("IIQQ", a, b, PTR, len(name)) + name + bytes(-len(name) & 3)
    elif op == 0xE7 and a and not c and error == (0x501 if b or a == 0xFFFFFFFF else 0x502):
        args = pack("III", a, b, c)
    elif not a or (c and op not in (0xD1, 0xD2)):
        raise ValueError("invalid GLES shader probe arguments")
    elif op in (0x39, 0x4A) and b == 0xFFFFFFFF and error in (0, 0x501, 0x502):
        args = pack("IQQ", a, PTR, 4) + b"test"
    elif op == 0xBB and b <= 16 << 20 and error == 0x502:
        # Rejected exports have pointer tokens but no outputs.
        args = pack("IIQQQ", a, b, PTR, PTR, PTR)
    elif op == 0xD1 and binary and c == len(binary) and (b, error) in (
            (0x875F, 0x502), (0xFFFFFFFF, 0x500)):
        args = pack("IIQQ", a, b, PTR, c) + binary + bytes(-c & 3) + pack("I", c)
    elif op == 26 and a == 0xFFFFFFFF and not b and error == 0x500:
        args = pack("I", a)
    elif op == 98 and ((b == 0 and error in (0x501, 0x502)) or (b == 0xFFFFFFFF and error == 0x501)):
        args = pack("IIQQ", a, b, 0, 0)
    elif op in (20, 30, 32, 89, 130, 131) and not b and error in (0x501, 0x502):
        args = pack("I", a)
    elif op in (1, 37) and b and (error in (0x501, 0x502) or (op == 1 and not error)):
        # The first valid attach precedes the duplicate-attachment error.
        args = pack("II", a, b)
    elif op == 0xD2 and ((b == 0x8257 and c == 1 and error in (0x501, 0x502))
                         or (b == 0xFFFFFFFF and c == 1 and error == 0x500)
                         or (b == 0x8257 and c == 2 and error == 0x501)):
        args = pack("III", a, b, c)
    elif op == 97 and b == 0xFFFFFFFF and error == 0x500:
        # The only supported binary probe passes one shader and no binary.
        args = pack("IQQIIQI", 1, PTR, 1, a, b, 0, 0)
    else:
        raise ValueError("unverified GLES shader probe error")
    result = pack("I", 0) if op == 26 else b""
    if op in (0x39, 0x4A):
        result = pack("I", b)
    errors = pack("QI", 1, error) if error else pack("Q", 0)
    return (pack("I", 0x02000000 | op) + args + errors
            + result + pack("IQI", 0x0200003C, 0, error))


# These negative cases share a shader with five non-array uniforms. Resolve
# the locations the application queried rather than assuming numeric slots.
PROBE_UNIFORMS = {
    b"vec4_v": (0x7B, 0x7C), b"ivec4_f": (0x7D, 0x7E), b"uvec4_f": (0xE5, 0xE6),
    b"mat4_v": (0x81,), b"sampler_f": (0x71, 0x72),
}
PROBE_MATRICES = {
    0x7F: 4, 0x80: 9, 0x81: 16, 0xE8: 6, 0xE9: 8, 0xEA: 6,
    0xEB: 12, 0xEC: 8, 0xED: 12,
}


def attrib_format_probe_packet(log, offset):
    """Validate the captured VAO and limits before serializing pointer/format diagnostics."""
    if offset + 52 > len(log):
        raise ValueError("short GLES attribute probe")
    tag, op, index, size, kind, norm, value, client, vao, limit, rel, marker, error = (
        struct.unpack_from("<IIIiIIi6I", log, offset))
    if tag != 0x118 or marker != 0x10A or client > 1 or vao > 1:
        raise ValueError("invalid GLES attribute probe")
    if error != attrib_format_result(op, index, size, kind, norm, value, client, vao, limit, rel):
        raise ValueError("unexpected GLES attribute error")
    packet = pack("IIiI", 0x02000000 | op, index, size, kind)
    if op in (0x8C, 0x137):
        packet += pack("I", norm)
    packet += pack("i", value)
    if op in (0x8C, 0xF4):
        packet += pack("Q", PTR if client else 0)
    packet += pack("QI", 1, error) if error else pack("Q", 0)
    return packet + pack("IQI", 0x0200003C, 0, error), offset + 52


def sync_probe_packet(op, key, flags, timeout, result, error):
    expected = sync_probe_error(op, key, flags, timeout)
    if error != expected or result != (0x911D if op == 0x9A else 0):
        raise ValueError("unexpected GLES sync probe result")
    if op == 0xAA:
        args = pack("II", key, flags)
    elif op == 0xA1:
        args = pack("Q", key)
    else:
        if key not in (0, PTR):
            raise ValueError("unexpected GLES sync token")
        args = pack("QIQ", key, flags, timeout)
    packet = pack("I", 0x02000000 | op) + args
    packet += pack("QI", 1, error) if error else pack("Q", 0)
    if op == 0xAA:
        packet += pack("Q", 0)
    elif op == 0x9A:
        packet += pack("I", result)
    return packet + pack("IQI", 0x0200003C, 0, error)


def uniform_probe_packet(log, offset, locations):
    """Check the dEQP uniform payload and the application's next glGetError."""
    if offset + 16 > len(log):
        raise ValueError("truncated GLES uniform probe")
    program, tag, size = struct.unpack_from("<III", log, offset + 4)
    start = offset + 16
    end = start + size
    if tag != 0x102 or not 20 <= size <= 168 or end + 8 > len(log):
        raise ValueError("invalid GLES uniform packet")
    marker, error = struct.unpack_from("<II", log, end)
    command, location = struct.unpack_from("<Ii", log, start)
    op = command ^ 0x02000000
    matrix = op in PROBE_MATRICES
    if 0x6F <= op <= 0x7E:
        width = 1 + (op - 0x6F) // 4
    elif 0xDF <= op <= 0xE6:
        width = 1 + (op - 0xDF) // 2
    elif matrix:
        width = PROBE_MATRICES[op]
    else:
        raise ValueError("unexpected GLES uniform opcode")
    count, header = 1, 8
    if matrix or op % 2 == 0:  # Non-matrix opcodes pair each value setter with its vector form.
        header = 32 if matrix else 28
        if size < header + 8:
            raise ValueError("short GLES uniform vector")
        count = struct.unpack_from("<I", log, start + 8)[0]
        ptr, elements = struct.unpack_from("<QQ", log, start + header - 16)
        if (count not in (1, 2) or ptr != PTR or elements != count * width
                or (matrix and any(log[start + 12:start + 16]))):
            raise ValueError("invalid GLES uniform vector")
    # The probes use zero-filled scalars, vectors and matrices. The last
    # eight bytes are the ordinary recorder's placeholder error count.
    if size != header + count * width * 4 + 8 or any(log[start + header:end]):
        raise ValueError("unexpected GLES uniform probe data")
    if location == -1 and count == 1:
        valid = bool(program)
    elif location == -2 and program and count == 1:
        valid = False
    elif program and (program, location) in locations:
        valid = count == 1 and op in PROBE_UNIFORMS[locations[program, location]]
    else:
        raise ValueError("unknown GLES uniform probe location")
    if marker != 0x10A or error != (0 if valid else 0x502):
        raise ValueError("unverified GLES uniform error")
    errors = pack("QI", 1, error) if error else pack("Q", 0)
    return log[start:end - 8] + errors + pack("IQI", 0x0200003C, 0, error), end + 8, bool(error)


def attrib_value_probe_packet(log, offset):
    """Preserve scalar, inline float vector and counted integer setters."""
    if offset + 16 > len(log):
        raise ValueError("short attribute value probe")
    tag, op, index, limit = struct.unpack_from("<IIIi", log, offset)
    if tag != 0x117 or not 0 < limit <= index:
        raise ValueError("invalid attribute value probe index")
    if 0x84 <= op <= 0x8B:
        width = 1 + (op - 0x84) // 2
    elif 0xF0 <= op <= 0xF3:
        width = 4
    else:
        raise ValueError("invalid attribute value probe opcode")
    end = offset + 16 + width * 4
    if log[end:end + 8] != pack("II", 0x10A, 0x501):
        raise ValueError("missing attribute value probe error")
    packet = pack("II", 0x02000000 | op, index)
    if op & 1:
        packet += pack("QQ", PTR, width) if op >= 0xF0 else pack("Q", PTR)
    packet += log[offset + 16:end] + pack("QIIQI", 1, 0x501, 0x0200003C, 0, 0x501)
    return packet, end + 8


def vertex_array_probe_packet(log, offset):
    """Validate rejected VAO operations before serializing the application error."""
    if offset + 28 > len(log):
        raise ValueError("short vertex array probe")
    tag, op, arg, extra, limit, marker, error = struct.unpack_from("<IIIIiII", log, offset)
    if (tag, marker, error) != (0x11A, 0x10A, 0x502 if op == 0x327 else 0x501):
        raise ValueError("unexpected vertex array error")
    if op in (39, 43, 0xEF) and 0 < limit <= arg and (op == 0xEF or not extra):
        args = pack("II", arg, extra) if op == 0xEF else pack("I", arg)
    elif op in (0x328, 0x329) and (arg, extra, limit) == (0xFFFFFFFF, int(op == 0x329), 0):
        args = pack("IQ", arg, PTR if extra else 0)
    elif (op, arg, extra, limit) == (0x327, 0xFFFFFFFF, 0, 0):
        args = pack("I", arg)
    else:
        raise ValueError("invalid vertex array probe")
    tail = pack("QIIQI", 1, error, 0x0200003C, 0, error)
    return pack("I", 0x02000000 | op) + args + tail, offset + 28


def query_probe_packet(log, offset):
    """Preserve the ordered query sequence and its original error observations."""
    if offset + 24 > len(log):
        raise ValueError("short GLES query probe")
    tag, op, a, b, marker, error = struct.unpack_from("<6I", log, offset)
    if tag != 0x115:
        raise ValueError("unexpected GLES query opcode")
    # dEQP closes simultaneous occlusion and feedback queries with one check.
    # A zero result for the pair establishes success for both ends.
    if (op, a, b) == (0xA8, 0x8C2F, 0) and log[offset + 16:offset + 40] == pack(
            "6I", 0x115, 0xA8, 0x8C88, 0, 0x10A, 0):
        return pack("IIQ", 0x020000A8, a, 0), offset + 16
    if marker != 0x10A:
        raise ValueError("missing GLES query error observation")
    if op in (0xAD, 0x9F) and (a, b, error) == (0xFFFFFFFF, int(op == 0xAD), 0x501):
        args = pack("IQ", a, PTR if b else 0)
    elif op in (0x8E, 0xA8):
        begin = op == 0x8E
        valid_name = (b != 0 or (a, error) == (0x8C2F, 0x502)) if begin else b == 0
        valid_result = ((a == 0xFFFFFFFF and error == 0x500)
                        or (a in (0x8C2F, 0x8C88) and error in (0, 0x502))
                        or (begin and a == 0x8D6A and error == 0x502))
        if not valid_name or not valid_result:
            raise ValueError("invalid GLES query probe arguments or error")
        args = pack("II", a, b) if begin else pack("I", a)
    else:
        raise ValueError("invalid GLES query probe")
    errors = pack("QI", 1, error) if error else pack("Q", 0)
    return pack("I", 0x02000000 | op) + args + errors + pack("IQI", 0x0200003C, 0, error), offset + 24


UNIFORM_QUERY_PROBES = {"get_" + name.lower(): uniform for name, uniform in UNIFORM_QUERIES.values()}


def uniform_query_packet(log, offset, probe, names):
    if offset + 32 > len(log):
        raise ValueError("short GLES uniform query probe")
    tag, op, program, location, size, active, marker, error = struct.unpack_from("<IIIiiIII", log, offset)
    if (tag != 0x11E or op not in UNIFORM_QUERIES or probe != "get_" + UNIFORM_QUERIES[op][0].lower()
            or marker != 0x10A or error != uniform_query_error(op, program, location, size, active, names)):
        raise ValueError("invalid GLES uniform query probe")
    packet = pack("IIi", 0x02000000 | op, program, location)
    if op >= 0x24A:
        packet += pack("i", size)
    return packet + pack("QQIIQI", PTR, 1, error, 0x0200003C, 0, error), offset + 32


def vertex_query_packet(log, offset):
    """Only the failed call and the application's immediate error query are serialized."""
    if offset + 28 > len(log):
        raise ValueError("short GLES vertex query")
    tag, op, index, pname, limit, marker, error = struct.unpack_from("<7I", log, offset)
    if tag != 0x120 or marker != 0x10A:
        raise ValueError("missing GLES vertex query error")
    if op == 0xB6 and index and pname == 0xFFFFFFFF and not limit and error == 0x502:
        args = pack("IQQ", index, PTR, 12) + b"gl_FragColor" + pack("QIi", 1, error, -1)
    elif error == vertex_query_error(op, index, pname, limit):
        args = pack("IIQQI", index, pname, PTR, 1, error)
    else:
        raise ValueError("invalid GLES vertex query")
    return pack("I", 0x02000000 | op) + args + pack("IQI", 0x0200003C, 0, error), offset + 28


def query_state_packet(log, offset, probe):
    """Failed getters have no array payload. Validate the paired application error."""
    if offset + 32 > len(log):
        raise ValueError("truncated GLES state query")
    tag, op, a, b, c, d, marker, error = struct.unpack_from("<8I", log, offset)
    names = {0xBA: "get_internalformativ", 0xBC: "get_query_objectuiv", 0xBD: "get_queryiv", 0xC1: "get_synciv"}
    if tag != 0x121 or marker != 0x10A or op not in names or probe != names[op]:
        raise ValueError("invalid GLES state query")
    if op == 0xBA:
        args = struct.unpack_from("<IIIi", log, offset + 8)
        wire = pack("IIIiQ", *args, PTR)
    elif op == 0xC1:
        if a > 1 or d:
            raise ValueError("invalid sync query token")
        args = (PTR if a else 0, b, struct.unpack_from("<i", log, offset + 16)[0])
        wire = pack("QIiQQ", *args, PTR, PTR)
    else:
        if c or d:
            raise ValueError("invalid query padding")
        args = (a, b)
        wire = pack("IIQ", *args, PTR)
    if error != state_query_error(op, args):
        raise ValueError("inconsistent GLES query error")
    return pack("I", 0x02000000 | op) + wire + pack("QIIQI", 1, error, 0x0200003C, 0, error), offset + 32


def shader_state_packet(log, offset):
    if offset + 28 > len(log):
        raise ValueError("short shader state probe")
    tag, op, key, arg, kind, marker, error = struct.unpack_from("<7I", log, offset)
    if tag != 0x11D or marker != 0x10A or error != shader_state_error(op, key, arg, kind):
        raise ValueError("invalid shader state probe")
    packet = pack("IIIQ", 0x02000000 | op, key, arg, PTR)
    if op not in (0x41, 0x46):
        packet += pack("Q", PTR)
    return packet + pack("QIIQI", 1, error, 0x0200003C, 0, error), offset + 28


def texture_query_packet(log, offset):
    """Preserve the scalar result and the application's own error check."""
    if offset + 28 > len(log):
        raise ValueError("short GLES texture query")
    tag, op, target, pname, bits, marker, error = struct.unpack_from("<7I", log, offset)
    if (tag != 0x11B or op not in (0x48, 0x49) or target not in (0xDE1, 0x8513)
            or marker != 0x10A or error):
        raise ValueError("invalid GLES texture query")
    value = struct.unpack_from("<f", log, offset + 16)[0] if op == 0x48 else bits
    if value not in TEXTURE_QUERY_VALUES.get(pname, ()):
        raise ValueError("unexpected GLES texture query result")
    packet = pack("IIIQQQI", 0x02000000 | op, target, pname, PTR, 0, 1, bits)
    return packet + pack("IQI", 0x0200003C, 0, 0), offset + 28


def raster_probe_packet(log, offset):
    """Pair negative raster state setters with the application's glGetError."""
    if offset + 8 > len(log):
        raise ValueError("truncated GLES raster probe")
    tag, op = struct.unpack_from("<II", log, offset)
    if tag != 0x114 or op not in RASTER_OPS:
        raise ValueError("unexpected GLES raster opcode")
    fmt = "<" + SCALAR[op][1].replace("u", "I")
    start = offset + 8
    end = start + struct.calcsize(fmt)
    if end + 8 > len(log):
        raise ValueError("truncated GLES raster probe")
    args = struct.unpack_from(fmt, log, start)
    marker, error = struct.unpack_from("<II", log, end)
    if marker != 0x10A or not error or error != raster_error(op, args, None):
        raise ValueError("unverified GLES raster error")
    tail = pack("QIIQI", 1, error, 0x0200003C, 0, error)
    return pack("I", 0x02000000 | op) + log[start:end] + tail, end + 8


def encode(log, frames, *, state_maps=False, format_probe=False, indirect_probe=False, buffer_read=False,
           shader_probe=False, uniform_probe=False, fragment_probe=False, vertex_probe=False,
           state_probe=None, texture_query=False, buffer_upload="sub_data", buffer_usage=0x88E5):
    read_modify = buffer_read and buffer_upload in ("map_read_write", "map_read_write_partial")
    partial_write = buffer_upload in ("map_write_partial", "map_read_write_partial")
    expected_reads = 2 if read_modify else 1
    if buffer_read:
        # GL_STREAM, STATIC and DYNAMIC, each with DRAW, READ or COPY.
        if (buffer_usage not in (0x88E0, 0x88E1, 0x88E2, 0x88E4, 0x88E5, 0x88E6, 0x88E8, 0x88E9, 0x88EA)
                or (not read_modify and buffer_upload not in ("sub_data", "map_write", "map_write_partial"))
                or (buffer_upload == "map_write" and buffer_usage not in (0x88E4, 0x88E5))
                or ((partial_write or read_modify) and buffer_usage != 0x88E4)):
            raise ValueError("invalid buffer read mode")
    probe_formats = []
    sizes = {
        15: 4,
        16: 16,
        19: 4,
        38: 4,
        42: 4,
        96: 16,
        141: 16,
        0x100: 16,
        0x101: 264,
        0x103: 4,
        0x104: 12,
        0x106: 28,
        0x107: 36,
        0x108: 36,  # GL_BGRA_EXT read, same rectangle layout
        0x10B: 36,  # RGBA8 read of an attachment initialized by glTexImage2D
    }
    offset = seen = 0
    config = surface = None
    swaps = []
    swap = egl(20, "QQII", DISPLAY, SURFACE, OK, 1)
    presented = False
    rejected_indirect = False
    rejected_shader = False
    rejected_uniform = False
    uniform_locations = {}
    shader_binary = None
    commands = bytearray()
    map_reads = []
    map_queries = []
    bindings = {}
    allocation = upload = buffer_id = None
    capacity = 0
    write_size = 0
    initial_store = None
    completed_reads = 0
    cleared = attachment_cleared = typed = dispatched = drawn = unsupported = False
    size = 0
    while offset < len(log):
        if offset + 4 > len(log):
            raise ValueError("truncated GLES log")
        code = struct.unpack_from("<I", log, offset)[0]
        if code == 0xFFFFFFFF:
            # Continue past unsupported setup calls to give the caller a
            # specific diagnostic if the workload subsequently draws.
            unsupported = True
            offset += 4
            continue
        if code == 0x105:
            raise ValueError("unsupported GLES draw or vertex data")
        if code == 0x120:
            if not state_probe:
                raise ValueError("unexpected GLES vertex query")
            packet, offset = vertex_query_packet(log, offset)
            commands += packet
            continue
        if code == 0x121:
            packet, offset = query_state_packet(log, offset, state_probe)
            commands += packet
            continue
        if code == 0x11F:
            packet, offset = active_query_packet(log, offset, state_probe, PTR)
            commands += packet
            continue
        if code == 0x11C:
            packet, offset = state_probe_packet(log, offset, state_probe, PTR)
            commands += packet
            continue
        if code == 0x11D:
            if not state_probe:
                raise ValueError("unexpected shader state probe")
            packet, offset = shader_state_packet(log, offset)
            commands += packet
            continue
        if code == 0x11E:
            packet, offset = uniform_query_packet(log, offset, state_probe, uniform_locations)
            commands += packet
            continue
        if code == 0x11B:
            if not texture_query:
                raise ValueError("unexpected GLES texture query")
            packet, offset = texture_query_packet(log, offset)
            commands += packet
            continue
        if code in (0x117, 0x118, 0x119, 0x11A):
            if not vertex_probe:
                raise ValueError("unexpected GLES vertex probe")
            if code == 0x117:
                packet, offset = attrib_value_probe_packet(log, offset)
            elif code == 0x118:
                packet, offset = attrib_format_probe_packet(log, offset)
            elif code == 0x119:
                packet, offset = vertex_draw_probe_packet(log, offset)
            else:
                packet, offset = vertex_array_probe_packet(log, offset)
            commands += packet
            continue
        if code == 0x115:
            if not fragment_probe:
                raise ValueError("unexpected GLES query probe")
            packet, offset = query_probe_packet(log, offset)
            commands += packet
            continue
        if code == 0x113:
            if not uniform_probe:
                raise ValueError("unexpected GLES uniform probe")
            packet, offset, rejected = uniform_probe_packet(log, offset, uniform_locations)
            commands += packet
            rejected_uniform |= rejected
            continue
        if code == 0x114:
            if not fragment_probe:
                raise ValueError("unexpected GLES raster probe")
            packet, offset = raster_probe_packet(log, offset)
            commands += packet
            continue
        if code == 0x112:
            if not shader_probe or offset + 28 > len(log):
                raise ValueError("unexpected or truncated GLES shader probe")
            op, a, b, c, marker, error = struct.unpack_from("<6I", log, offset + 4)
            if marker != 0x10A:
                raise ValueError("missing GLES shader probe error")
            commands += shader_error_packet(op, a, b, c, error, shader_binary)
            rejected_shader |= bool(error)
            offset += 28
            continue
        if code == 0x116:
            if not fragment_probe or offset + 40 > len(log):
                raise ValueError("unexpected or truncated GLES sync probe")
            op, key, flags, timeout, result, marker, error = struct.unpack_from("<IQIQIII", log, offset + 4)
            if marker != 0x10A:
                raise ValueError("missing GLES sync probe error")
            commands += sync_probe_packet(op, key, flags, timeout, result, error)
            offset += 40
            continue
        if code == 0x110:
            packet, offset = texture_upload_probe(log, offset)
            commands += packet
            continue
        if code in (0x109, 0x10C, 0x10D, 0x10E, 0x10F, 0x111):
            # Only an immediate glGetError can be attributed to this call.
            name, opcode, length, allowed = {
                0x109: ("blit", 0x95, 44, (0, 0x500, 0x501, 0x502, 0x506)),
                0x10C: ("copy image", 0x140, 64, (0, 0x500, 0x501, 0x502)),
                0x10D: ("mipmap", 0x35, 8, (0, 0x500, 0x502)),
                0x10E: ("geometry draw", 0x28, 24, (0x502,)),
                0x10F: ("texture parameter", None, 20, (0x500, 0x501, 0x502)),
                0x111: ("indirect draw", None, 36, (0x500, 0x501, 0x502)),
            }[code]
            end = offset + length
            if end + 8 > len(log):
                raise ValueError(f"short GLES {name} probe")
            marker, error = struct.unpack_from("<II", log, end)
            if marker != 0x10A or error not in allowed:
                raise ValueError(f"unverified GLES {name} error")
            if code == 0x10E:
                mode, first, count, clients = struct.unpack_from("<IIIQ", log, offset + 4)
                if (not (mode <= 6 or 10 <= mode <= 13) or clients
                        or not 1 <= count <= 1_000_000 - first):
                    raise ValueError("invalid GLES geometry draw probe")
                # An invalid draw cannot initialize the readback surface.
            if code == 0x111:
                if not indirect_probe or rejected_indirect:
                    raise ValueError("unexpected GLES indirect draw probe")
                commands += indirect_draw_probe(log[offset + 4:end], error)
                rejected_indirect = True
            elif code == 0x10F:
                commands += texture_parameter_probe(log[offset + 4:end], error)
            else:
                commands += pack("I", 0x02000000 | opcode) + log[offset + 4:end]
            commands += pack("QI", 1, error) if error else pack("Q", 0)
            commands += pack("IQI", 0x0200003C, 0, error)
            offset = end + 8
            continue
        if code == 0x102:
            # The native layer serialized an input GLES call.
            if offset + 8 > len(log):
                raise ValueError("short GLES packet")
            length = struct.unpack_from("<I", log, offset + 4)[0]
            end = offset + 8 + length
            if length < 12 or length % 4 or end > len(log) or log[offset + 11] != 2:
                raise ValueError("invalid GLES packet")
            op = struct.unpack_from("<I", log, offset + 8)[0] & 0xFFFFFF
            if op in (0x17, 0x18) and (length != 44 or any(log[end - 8:end])):
                # Eight scalars, no pixel blob. Error probes use the 0x110 path.
                raise ValueError("invalid GLES texture copy packet")
            if op == 0x42:
                if length != 40:
                    raise ValueError("invalid renderbuffer query size")
                target, pname, ptr, errors, count, result = struct.unpack_from("<IIQQQi", log, offset + 12)
                if (target != 0x8D41 or pname not in RENDERBUFFER_QUERIES or ptr != PTR
                        or errors or count != 1 or result < 0):
                    raise ValueError("invalid renderbuffer query")
            if op in (0x4E, 0x4F):
                if length != 52:
                    raise ValueError("invalid current vertex attribute size")
                pname, ptr, errors, count = struct.unpack_from("<IQQQ", log, offset + 16)
                if (pname, ptr, errors, count) != (0x8626, PTR, 0, 4):
                    raise ValueError("invalid current vertex attribute query")
            if op == 0x4A and (uniform_probe or state_probe in UNIFORM_QUERY_PROBES):
                if length < 40:
                    raise ValueError("short GLES uniform query")
                program, ptr, n = struct.unpack_from("<IQQ", log, offset + 12)
                errors, location = struct.unpack_from("<Qi", log, end - 12)
                name = log[offset + 32:offset + 32 + n]
                if (not program or ptr != PTR or errors or location < 0 or length != 36 + ((n + 3) & ~3)
                        or not (name in PROBE_UNIFORMS if uniform_probe else name == UNIFORM_QUERY_PROBES[state_probe])
                        or uniform_locations.setdefault((program, location), name) != name):
                    raise ValueError("invalid GLES uniform query")
            if op == 0xBB:
                if not shader_probe or length < 60:
                    raise ValueError("unexpected GLES program binary export")
                key, cap, lp, fp, ptr, errs, size, fmt, n = struct.unpack_from("<II4QIIQ", log, offset + 12)
                if (not key or not lp or not fp or not ptr or errs or fmt != 0x875F or
                        not 0 < cap == size == n <= 16 << 20 or length != 60 + ((n + 3) & ~3)):
                    raise ValueError("invalid GLES program binary export")
                shader_binary = log[offset + 68:offset + 68 + n]
            if op in (0x21B, 0x21C):
                if length != (24 if op == 0x21B else 40) or any(log[end-8:end]):
                    raise ValueError("invalid texture buffer packet")
                target, internal, name = struct.unpack_from("<III", log, offset + 12)
                if target != 0x8C2A or internal not in TEXTURE_BUFFER_FORMATS or not name:
                    raise ValueError("invalid texture buffer attachment")
                if op == 0x21C:
                    start, count = struct.unpack_from("<qq", log, offset + 24)
                    if start < 0 or count <= 0 or start + count > 128 << 20:
                        raise ValueError("invalid texture buffer range")
            if op in (0x10C, 0x10D):
                if length != 44:
                    raise ValueError("invalid texture buffer query size")
                target, level, pname, ptr, errors, count = struct.unpack_from("<IiIQQQ", log, offset + 12)
                if (target not in (0x0DE1, 0x8C2A) or level or pname not in TEXTURE_BUFFER_QUERIES
                        or not ptr or errors or count != 1):
                    raise ValueError("invalid texture buffer query")
            if buffer_read and op == 3:
                if length != 20 or any(log[end-8:end]):
                    raise ValueError("invalid buffer read binding")
                target, name = struct.unpack_from("<II", log, offset + 12)
                if target == allocation and name != buffer_id and (write_size or len(map_reads) != completed_reads):
                    raise ValueError("changed mapped buffer binding")
                bindings[target] = name
            if buffer_read and op == 12:
                if length < 36 or allocation is not None:
                    raise ValueError("invalid buffer read allocation")
                allocation, capacity, ptr = struct.unpack_from("<IQQ", log, offset + 12)
                usage, errors = struct.unpack_from("<IQ", log, end - 12)
                buffer_id = bindings.get(allocation)
                if (allocation not in (0x8892, 0x8893, 0x8F36, 0x8F37, 0x88EB, 0x88EC, 0x8C8E, 0x8A11)
                        or not buffer_id or not 0 < capacity <= 64 << 20
                        or usage != buffer_usage or errors):
                    raise ValueError("unexpected buffer read allocation")
                if partial_write or read_modify:
                    # Untouched bytes must come from the application's initial
                    # store. Never fill them from the eventual readback.
                    if (ptr != PTR or capacity != 1019 or length != 44 + ((capacity + 3) & ~3)
                            or struct.unpack_from("<Q", log, offset + 32)[0] != capacity
                            or any(log[offset + 40 + capacity:end - 12])):
                        raise ValueError("invalid initialized buffer allocation")
                    initial_store = log[offset + 40:offset + 40 + capacity]
                elif ptr or length != 36:
                    raise ValueError("expected empty buffer allocation")
            if buffer_read and op == 13:
                # One full sub-data upload, including four-byte packet padding.
                if (buffer_upload != "sub_data" or not capacity or upload is not None
                        or length != 48 + ((capacity + 3) & ~3)):
                    raise ValueError("invalid buffer read upload")
                upload, start, count, ptr, extent = struct.unpack_from("<IQQQQ", log, offset + 12)
                if (upload != allocation or bindings.get(upload) != buffer_id
                        or not ptr or (start, count, extent) != (0, capacity, capacity)
                        or any(log[end-8:end])):
                    raise ValueError("incomplete buffer read upload")
            if (state_maps or buffer_read) and op == 0xCF:
                if length < 52:
                    raise ValueError("invalid state map packet")
                target, start, count, access, errors, token, payload_size = struct.unpack_from(
                    "<IQQIQQQ", log, offset + 12
                )
                if errors or not token or length != 52 + ((payload_size + 3) & ~3):
                    raise ValueError("invalid state map result")
                if read_modify and access == 3:
                    # This is the pre-write input. Only the subsequent unmap
                    # contains the updated bytes, including partial updates.
                    if (initial_store is None or payload_size != count or
                            log[offset + 60:offset + 60 + count] != initial_store[start:start + count]
                            or any(log[offset + 60 + count:end])):
                        raise ValueError("invalid read-write map contents")
                elif payload_size:
                    raise ValueError("invalid state map result")
                if buffer_read:
                    if (target != allocation or bindings.get(target) != buffer_id
                            or len(map_reads) != completed_reads or completed_reads == expected_reads
                            or write_size or not 0 < count <= 16 << 20 or start + count > capacity):
                        raise ValueError("unexpected buffer read map")
                    if read_modify and (completed_reads == 0 or upload is not None):
                        # Verify the entire store before and after the update.
                        if access != 1 or start or count != capacity:
                            raise ValueError("expected a full buffer read")
                    elif read_modify or (access == 2 and (buffer_upload == "map_write" or partial_write)):
                        expected = (17, 501) if partial_write else (0, capacity)
                        if upload is not None or access != (3 if read_modify else 2) or (start, count) != expected:
                            raise ValueError("unexpected buffer write map")
                        write_size = count
                    elif access != 1 or target != upload:
                        raise ValueError("unexpected buffer read map")
                    elif buffer_upload != "sub_data" and buffer_usage == 0x88E4 and (start or count != capacity):
                        raise ValueError("expected a full read after a buffer write")
                if access == 1:
                    map_reads.append((target, start, count))
            if buffer_read and op == 0x311:
                # Only a write unmap carries bytes. The later read unmap
                # has an empty blob even when its range covers the full store.
                amount = write_size
                padded = (amount + 3) & ~3
                if (length != 28 + padded or allocation is None
                        or bindings.get(allocation) != buffer_id
                        or struct.unpack_from("<IQ", log, offset + 12) != (allocation, amount)
                        or any(log[offset + 24 + amount:end - 12])
                        or struct.unpack_from("<QI", log, end - 12) != (0, 1)):
                    raise ValueError("invalid buffer read unmap")
                if write_size:
                    write_size = 0
                    upload = allocation
                elif seen == len(map_reads) == completed_reads + 1:
                    completed_reads += 1
                else:
                    raise ValueError("unexpected buffer read unmap")
            if state_maps and op in (0x3B, 0xB4):
                width = 4 if op == 0x3B else 8
                if length != 36 + width:
                    raise ValueError("invalid mapped state query size")
                target, pname, ptr, errors, count = struct.unpack_from("<IIQQQ", log, offset + 12)
                if not ptr or errors or count != 1:
                    raise ValueError("invalid mapped state query")
                if pname == 0x911F and int.from_bytes(log[end-width:end], "little") == 1:
                    map_queries.append(target)
            if op in (0xFC, 0xFD):
                dispatched = True
            if op in DRAW_APIS:
                drawn = True
            if op in (0x97, 0x98, 0x99):
                # A color attachment can be populated entirely with
                # glClearBuffer{fv,iv,uiv}. Depth/stencil clears do not count.
                if struct.unpack_from("<I", log, offset + 12)[0] == 0x1800:
                    if length not in (52, 56):
                        raise ValueError("invalid GLES color clear size")
                    pointer, count = struct.unpack_from("<QQ", log, offset + 20)
                    if not pointer or count != 4:
                        raise ValueError("expected four GLES color clear values")
                    if length == 56 and struct.unpack_from("<QI", log, end - 12) == (1, 0x501):
                        pass  # An out-of-range index did not write any pixels.
                    elif length == 52 and not int.from_bytes(log[end-8:end], "little"):
                        attachment_cleared = cleared = True
                    else:
                        raise ValueError("invalid GLES color clear error")
            commands.extend(log[offset + 8 : end])
            offset = end
            continue
        if code not in sizes:
            raise ValueError(
                "unsupported GLES operation, expected a supported clear, draw or compute workload"
            )
        end = offset + 4 + sizes[code]
        if end > len(log):
            raise ValueError("short GLES event")
        payload = log[offset + 4 : end]
        offset = end
        if code == 0x101:
            if config:
                raise ValueError("multiple EGL configurations")
            config = payload
        elif code == 0x104:
            w, h, version = struct.unpack("<III", payload)
            if (
                typed
                or surface not in (None, (w, h, version))
                or version != 3
                or not 0 < w <= 4096
                or not 0 < h <= 4096
            ):
                raise ValueError("expected one GLES3 context for typed readbacks")
            surface = (w, h, version)
            typed = True
        elif code == 0x103:
            if not typed:
                raise ValueError("typed readback before graphics or compute setup")
            seen += 1
            chunk = int.from_bytes(payload, "little")
            if not chunk:
                raise ValueError("zero length typed readback")
            if state_maps and (chunk != 16 or seen != len(map_reads)):
                raise ValueError("unmatched state map readback")
            if buffer_read and (seen != len(map_reads) or chunk != map_reads[-1][2]):
                raise ValueError("unmatched buffer readback")
            size += chunk
            if size > 256 << 20:
                raise ValueError("typed output too large")
        elif code in (0x100, 0x106, 0x107, 0x108, 0x10B):
            if code in (0x106, 0x107, 0x108, 0x10B):
                w, h, version, x, y, rw, rh = struct.unpack_from("<7I", payload)
                fw, fh = struct.unpack_from("<2I", payload, 28) if code != 0x106 else (w, h)
                if not (0 < rw <= fw - x and 0 < rh <= fh - y and max(fw, fh) <= 4096):
                    raise ValueError("invalid RGBA8 read rectangle")
                read = True
            else:
                w, h, version, read = struct.unpack("<4I", payload)
                x, y, rw, rh = 0, 0, w, h
            if (
                not 0 < w <= 4096
                or not 0 < h <= 4096
                or version not in (2, 3)
                or surface not in (None, (w, h, version))
                or not (cleared or drawn or code == 0x10B or (format_probe and read and (x, y, rw, rh) == (0, 0, 1, 1)))
            ):
                raise ValueError("expected one GLES2/3 surface with clear or draw")
            surface = (w, h, version)
            seen += 1
            size += rw * rh * 4
            if read:
                fmt = 0x80E1 if code == 0x108 else 0x1908
                if format_probe:
                    probe_formats.append(fmt)
                commands += pack("7IQQQ", 0x0200005C, x, y, rw, rh, fmt, 0x1401, PTR, 0, 0)
            else:
                presented = True
            swaps.append(len(commands))
            commands += swap
        else:
            if code == 15:  # glClear can populate typed color attachments too.
                mask = int.from_bytes(payload, "little")
                if mask & 0x4000 and not mask & ~0x4500:
                    cleared = True
            commands += pack("I", 0x02000000 | code) + payload + bytes(8)
    if indirect_probe and not rejected_indirect:
        raise ValueError("missing GLES indirect draw probe")
    if shader_probe and not rejected_shader:
        raise ValueError("missing GLES shader probe")
    if uniform_probe and not rejected_uniform:
        raise ValueError("missing GLES uniform probe")
    if dispatched and drawn and (typed or not seen):
        raise ValueError("mixed graphics and compute workloads are unsupported")
    if buffer_read:
        if (not typed or completed_reads != expected_reads or seen != expected_reads
                or drawn or dispatched or attachment_cleared or swaps):
            raise ValueError("incomplete buffer readback")
    elif typed and state_maps:
        targets = [0x8892, 0x8F36, 0x8C8E, 0x8A11]
        if (map_reads != [(t, 0, 16) for t in targets] or map_queries != targets
                or seen != 4 or size != 64 or drawn or dispatched or swaps):
            raise ValueError("incomplete buffer state readbacks")
    elif typed and not (drawn or dispatched or cleared):
        raise ValueError("typed readback without a recorded draw, color clear or dispatch")
    if unsupported:
        raise ValueError(
            "unsupported GLES operation, expected a supported clear, draw or compute workload"
        )
    if not config or not surface or seen != frames:
        raise ValueError(f"expected {frames} full GLES frames, observed {seen}")
    if format_probe and (probe_formats != [0x1908, 0x80E1] or presented or size != 8
                         or drawn or cleared or typed or dispatched):
        raise ValueError("expected a pair of one-pixel format probes")
    if typed and (presented or size > 256 << 20):
        raise ValueError("unsupported present or oversized typed readback")
    # A typed framebuffer may also have normalized color attachments.
    # In that case keep raw read calls in order and avoid synthetic swaps.
    if swaps and (typed or format_probe):
        view = memoryview(commands)
        starts = [0] + [offset + len(swap) for offset in swaps]
        commands = bytearray().join(
            view[start:end] for start, end in zip(starts, swaps + [len(view)])
        )
    commands += egl(16, "QQQQII", DISPLAY, 0, 0, 0, OK, 1)
    commands += egl(6, "QQII", DISPLAY, CONTEXT, OK, 1)
    commands += egl(7, "QQII", DISPLAY, SURFACE, OK, 1)
    commands += egl(21, "QII", DISPLAY, OK, 1)
    return setup(*surface, config) + commands, size, dispatched and not drawn


def record(command, out, rgba=None, frames=1):
    with TemporaryDirectory() as tmp:
        events = Path(tmp) / "events"
        env = environment(Path(tmp) / "proxy", rgba)
        env["MTK_GLES_EVENTS"] = str(events)
        subprocess.run(command, check=True, env=env)
        if not events.is_file() or events.stat().st_size > 512 << 20:
            raise ValueError("missing or oversized GLES event stream")
        calls, size, compute = encode(
            events.read_bytes(), frames, state_maps=env.get("MTK_GLES_STATE_MAPS") == "1",
            buffer_read=env.get("MTK_GLES_BUFFER_READ") == "1",
            buffer_upload=env.get("MTK_GLES_BUFFER_UPLOAD", "sub_data"),
            buffer_usage=int(env.get("MTK_GLES_BUFFER_USAGE", str(0x88E5))),
            format_probe=os.getenv("MTK_GLES_FORMAT_PROBE") == "1",
            indirect_probe=env.get("MTK_GLES_INDIRECT_PROBE") == "1",
            shader_probe=env.get("MTK_GLES_SHADER_PROBE") == "1",
            uniform_probe=env.get("MTK_GLES_UNIFORM_PROBE") == "1",
            fragment_probe=env.get("MTK_GLES_FRAGMENT_PROBE") == "1",
            state_probe=env.get("MTK_GLES_STATE_PROBE"),
            vertex_probe="MTK_GLES_VERTEX_PROBE" in env,
            texture_query=env.get("MTK_GLES_TEXTURE_QUERY") == "1",
        )
        if rgba and (not Path(rgba).is_file() or Path(rgba).stat().st_size != size):
            raise ValueError("incomplete GLES live output")
        with ZipFile(out, "x", ZIP_DEFLATED) as archive:
            archive.writestr(
                "0.calls.pvrcbn.part", metadata(compute) + pack("I", len(calls)) + calls
            )
