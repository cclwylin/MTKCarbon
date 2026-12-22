"""Standalone replay of trusted GLES 2/3 pbuffer captures on Mesa EGL.

Input is a 0.17 Linux capture with one active GL context at a time. GL objects are recreated locally.
Captured addresses are presence flags and identities, never native pointers.
Output is RGBA8 in glReadPixels order (bottom row first), or an ordered
sequence of raw SSBO, atomic-counter, RGBA16 and RGBA32F/I/UI readbacks.
"""

import ctypes as C
import heapq
import math
import os
import struct
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from full_stream import _read
from gles_state_blocks import PROBES as ACTIVE_PROBES, rejected_active_query
from gles_state import STATE_CALLS, replay_state_error


READ_WRITE_MODES = ("map_read_write", "map_read_write_partial")
MAPPED_UPLOAD_MODES = ("map_write", "map_write_partial", *READ_WRITE_MODES)
HOST_MAP_TARGETS = (0x8892, 0x8893, 0x8F36, 0x8F37, 0x88EB, 0x88EC, 0x8C8E, 0x8A11)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


@cache
def packet_layout(fmt):
    # Formats are static in this decoder. A shared dEQP suite can contain
    # millions of repeated scalar state resets between test cases.
    return struct.Struct("<" + fmt)


class Stream:
    def __init__(self, path):
        self.external_threads = {}
        threads, external = _read(Path(path), external_threads=self.external_threads, gles=True)
        require(threads, "missing GLES calls")
        self.data = threads[0]
        # A context can move between EGL threads. Queue the first run of
        # each worker and resume by global UID at decoded command boundaries.
        self.pending = []
        self.uid = 0
        self.thread = 0
        for idx, worker in enumerate(threads[1:], 1):
            require(len(worker) > 8, "empty GLES worker thread")
            marker, uid = struct.unpack_from("<II", worker)
            require(marker == 1 and uid, "invalid GLES worker header")
            heapq.heappush(self.pending, (uid, idx, 8, worker))
        # GLES stores large payloads in monotonically numbered external
        # records. Calls use a 64-bit all-ones length at those positions.
        self.external_uids = sorted(external, reverse=True)
        self.external = [external[k] for k in self.external_uids]
        self.pos = 0

    def ready(self):
        if self.pos < len(self.data):
            require(self.pos + 4 <= len(self.data), "truncated GLES command")
            if struct.unpack_from("<I", self.data, self.pos)[0] != 1:
                return True
            self.tag(1)
            uid = self.get()
            require(
                uid > self.uid and self.pos < len(self.data),
                "invalid GLES thread switch",
            )
            heapq.heappush(self.pending, (uid, self.thread, self.pos, self.data))
        if not self.pending:
            return False
        uid, self.thread, self.pos, self.data = heapq.heappop(self.pending)
        require(uid > self.uid, "unordered GLES thread switch")
        self.uid = uid
        return True

    def take(self, n):
        end = self.pos + n
        require(0 <= n and end <= len(self.data), "truncated GLES packet")
        start, self.pos = self.pos, end
        return self.data[start:end]

    def get(self, fmt="I"):
        s = packet_layout(fmt)
        end = self.pos + s.size
        require(end <= len(self.data), "truncated GLES packet")
        values = s.unpack_from(self.data, self.pos)
        self.pos = end
        return values[0] if len(values) == 1 else values

    def blob(self, unit=1, limit=16 << 20):
        length = self.get("Q")
        if length == 0xFFFFFFFFFFFFFFFF:
            require(self.external, "missing external array")
            view = self.external.pop()
            require(
                0 <= len(view) - 4 <= limit and (len(view) - 4) % unit == 0,
                "invalid external GLES array size",
            )
            return bytes(view[4:])
        n = length * unit
        require(n <= limit, "oversized GLES array")
        return self.take((n + 3) & ~3)[:n]

    def attrs(self, pointer=True):
        if pointer and not self.get("Q"):
            return {}
        v = self.blob(4, 16384)
        require(len(v) % 8 == 0, "odd EGL attribute list")
        return dict(struct.iter_unpack("<II", v))

    def tag(self, expected):
        require(self.get() == expected, f"expected tag 0x{expected:x}")

    def manifest(self, gl):
        if not gl:
            self.take(8)
        self.tag(0x41D)
        while self.get():
            self.blob()
        if not gl:
            self.tag(0)
            return
        # 0x41a encodes driver capabilities with version-specific scalar,
        # array and 64-bit values. The surface size trailer ends that section.
        self.tag(0x41A)
        for pos in range(self.pos, min(len(self.data) - 27, self.pos + 65536), 4):
            if struct.unpack_from("<I", self.data, pos)[0] != 0x41B:
                continue
            w, h, tag, w2, h2, end = struct.unpack_from("<6I", self.data, pos + 4)
            if (tag, w2, h2, end) == (0x41C, w, h, 0):
                self.pos = pos + 28
                return
        raise ValueError("missing GL capabilities trailer")


I, U, P, F, B = C.c_int32, C.c_uint32, C.c_void_p, C.c_float, C.c_ubyte
TYPES = {"i": I, "u": U, "p": P, "f": F, "b": B, "q": C.c_ssize_t, "Q": C.c_uint64}


# GL format and type determine the byte extent, including client row padding.
TYPED_PIXELS = {
    (0x1908, 0x1403): (8, "RGBA16"),
    (0x1908, 0x1406): (16, "RGBA32F"),
    (0x8D99, 0x1404): (16, "RGBA32I"),
    (0x8D99, 0x1405): (16, "RGBA32UI"),
}


@dataclass(frozen=True)
class PixelPack:
    """Layout of written pixels within the pack destination, in bytes."""

    start: int
    stride: int
    row: int
    rows: int

    @property
    def extent(self):
        return self.start + (self.rows - 1) * self.stride + self.row

    def pixels(self, data):
        require(len(data) >= self.extent, "short pixel pack destination")
        if self.stride == self.row:
            return data[self.start : self.extent]
        return b"".join(
            data[i : i + self.row] for i in range(self.start, self.extent, self.stride)
        )


def pixel_pack(c, w, h, unit):
    alignment = c.binding(0xD05)
    require(alignment in (1, 2, 4, 8), "invalid pack alignment")
    row_length = skip_rows = skip_pixels = 0
    if getattr(c, "es3", False):
        row_length = c.binding(0xD02)
        skip_rows = c.binding(0xD03)
        skip_pixels = c.binding(0xD04)
    require(
        0 < w <= 4096
        and 0 < h <= 4096
        and unit in (4, 8, 16)
        and (not row_length or row_length >= w)
        and min(skip_rows, skip_pixels) >= 0,
        "invalid or overlapping pixel pack rows",
    )
    stride = ((row_length or w) * unit + alignment - 1) & -alignment
    layout = PixelPack(skip_rows * stride + skip_pixels * unit, stride, w * unit, h)
    require(max(stride, layout.extent) <= 64 << 20, "pixel pack extent exceeds limit")
    return layout


def client_pixels(c, layout, unit):
    require(not c.bindings.get(0x88EB), "readback while pixel pack buffer bound")
    packing = pixel_pack(c, layout[2], layout[3], unit)
    dst = C.create_string_buffer(packing.extent)
    c.fn("glReadPixels", "iiiiuup")(*layout, dst)
    c.check()
    return packing.pixels(dst.raw)


@dataclass
class PackRead:
    """One pixel-pack transfer, followed by a mapped and a direct read."""

    buffer: int
    layout: tuple
    target: tuple
    packing: PixelPack
    data: bytes | None = None
    compared: bool = False
    unmapped: bool = False


# Driver callbacks outlive the registration call. Use a local function of the
# GLDEBUGPROC signature and a local token, never addresses from a recording.
@C.CFUNCTYPE(None, U, U, U, U, I, P, P)
def replay_debug_message(source, kind, number, severity, size, message, user):
    pass


DEBUG_USER = B()


class Context:
    def __init__(self):
        self.display = self.surface = self.context = None
        self.functions = {}
        self.egl = C.CDLL("libEGL.so.1")
        self.egl.eglGetProcAddress.argtypes = [C.c_char_p]
        self.egl.eglGetProcAddress.restype = P
        self.objects = {}
        self.vaos = {}
        self.samplers = {}
        self.pipelines = {}
        self.bound_pipeline = 0
        self.active_programs = {}
        self.queries = {}
        self.syncs = {}
        self.feedback_objects = {}
        self.feedback_slots = {}
        self.color_mask = bytes((1, 1, 1, 1))
        self.indexed_color_masks = {}
        self.query_targets = {}
        self.unpack_alignment = 4
        self.unpack_offsets = set()
        self.bound_program = 0
        self.divisors = {}
        self.index_bounds = {}
        self.buffers = {}
        self.textures = {}
        self.levels_2d = {}
        self.attachments_2d = {}
        self.fbos = {}
        self.rbos = {}
        self.uniform_locations = {}
        self.uniform_names = {}
        self.uniform_writes = {}
        self.uniform_arrays = {}
        self.array_bindings = {}
        self.shaders_without_bindings = set()
        self.program_shaders = {}
        self.program_binary = None
        self.mapped = None
        self.arrays = {}
        self.enabled = set()
        self.vao = 0
        self.vertex_state = {}
        self.retained_elements = {}
        self.split_vaos = set()
        self.bindings = {}
        self.buffer_data = {}
        self.buffer_sizes = {}
        self.restart = False
        self.pack_read = None
        self.debug_tokens = (0, 0)

    def uniform_target(self, loc):
        # A nonzero glUseProgram overrides the pipeline's active program.
        program = self.bound_program or self.active_programs.get(self.bound_pipeline, 0)
        return self.objects.get(program), self.uniform_locations.get((program, loc), I(loc).value)

    def remember_uniform(self, program, location, kind, data, count=1, transpose_columns=0):
        if not program or location < 0 or not count:
            return
        width = len(data) // count
        writes = self.uniform_writes.setdefault(program, {})
        for i in range(count):
            item = data[i * width:(i + 1) * width]
            if transpose_columns:
                # The original upload stays row-major. glGetUniform* returns
                # each matrix in column-major order, including nonsquare ones.
                item = b"".join(item[j:j + 4] for col in range(transpose_columns)
                                for j in range(4 * col, width, 4 * transpose_columns))
            writes[location + i] = (kind, item)

    def bind_array(self, key):
        self.vertex_state[self.vao] = (
            self.arrays,
            self.enabled,
            self.divisors,
            self.bindings.get(0x8893, 0),
        )
        self.vao = key
        self.arrays, self.enabled, self.divisors, elements = self.vertex_state.get(
            key, ({}, set(), {}, 0)
        )
        self.bindings[0x8893] = elements

    def fn(self, name, fmt, result=None):
        key = name, fmt, result
        if key not in self.functions:
            ptr = self.egl.eglGetProcAddress(name.encode())
            require(ptr, "missing Mesa entry point " + name)
            self.functions[key] = C.CFUNCTYPE(result, *(TYPES[k] for k in fmt))(ptr)
        return self.functions[key]

    def start(self, width, height, version, attrs):
        require(
            0 < width <= 4096 and 0 < height <= 4096 and version in (2, 3),
            "unsupported pbuffer dimensions/version",
        )
        self.width, self.height = width, height
        self.es3 = version >= 3
        fn = self.fn
        self.display = d = fn("eglGetPlatformDisplay", "upp", P)(0x31DD, None, None)
        require(
            d and fn("eglInitialize", "ppp", U)(d, None, None),
            "Mesa surfaceless EGL initialization failed",
        )
        require(fn("eglBindAPI", "u", U)(0x30A0), "cannot bind EGL_OPENGL_ES_API")
        config = P()
        # Optional cross-player comparison on an RGB565 pbuffer. EGL sorts
        # by smallest buffer size when all color minima are zero. Check the
        # actual format since the available configurations vary by driver.
        rgb565 = os.getenv("MTK_GLES_RGB565") == "1"
        if rgb565:
            attrs = {**attrs, 0x3024: 0, 0x3023: 0, 0x3022: 0, 0x3021: 0}
        count = I()
        values = [0x3033, 1, 0x3040, 4 if version == 2 else 0x40]
        for tag in (0x3024, 0x3023, 0x3022, 0x3021, 0x3025, 0x3026, 0x3031):
            values.extend(
                (
                    tag,
                    attrs.get(tag, 8 if tag in (0x3021, 0x3022, 0x3023, 0x3024) else 0),
                )
            )
        options = (I * (len(values) + 1))(*values, 0x3038)
        require(
            fn("eglChooseConfig", "pppip", U)(
                d, options, C.byref(config), 1, C.byref(count)
            )
            and count.value == 1,
            "no compatible pbuffer configuration",
        )
        if rgb565:
            for tag, expected in zip((0x3024, 0x3023, 0x3022, 0x3021), (5, 6, 5, 0)):
                bits = I()
                require(fn("eglGetConfigAttrib", "ppip", U)(d, config, tag, C.byref(bits))
                        and bits.value == expected, "no matching RGB565 pbuffer")
        self.surface = fn("eglCreatePbufferSurface", "ppp", P)(
            d, config, (I * 5)(0x3057, width, 0x3056, height, 0x3038)
        )
        self.context = fn("eglCreateContext", "pppp", P)(
            d, config, None, (I * 3)(0x3098, version, 0x3038)
        )
        require(
            self.surface
            and self.context
            and fn("eglMakeCurrent", "pppp", U)(
                d, self.surface, self.surface, self.context
            ),
            "pbuffer creation failed",
        )

    def close(self):
        if self.display:
            self.fn("eglMakeCurrent", "pppp", U)(self.display, None, None, None)
            if self.context:
                self.fn("eglDestroyContext", "pp", U)(self.display, self.context)
            if self.surface:
                self.fn("eglDestroySurface", "pp", U)(self.display, self.surface)
            self.fn("eglTerminate", "p", U)(self.display)
            self.display = self.context = self.surface = None
            self.syncs.clear()

    def binding(self, key):
        value = I()
        self.fn("glGetIntegerv", "up")(key, C.byref(value))
        return U(value.value).value

    def attach_2d(self, target, slot, texture):
        # Keep the actual image-level dictionary alive until detached, even
        # when the texture name is deleted and then reused by another object.
        fbo = self.binding(0x8CAA if target == 0x8CA8 else 0x8CA6)
        slots = self.attachments_2d.setdefault(fbo, {})
        if texture:
            slots[slot] = self.levels_2d.setdefault(texture, {})
        else:
            slots.pop(slot, None)

    def color_extent(self):
        """Use the actual read attachment when the read target owns one."""
        get = self.fn("glGetIntegerv", "up")
        fbo, attachment = I(), I(0x8CE0)
        get(0x8CAA if self.es3 else 0x8CA6, C.byref(fbo))
        if not fbo.value:
            return self.width, self.height
        target = 0x8CA8 if self.es3 else 0x8D40
        if self.es3:
            get(0x0C02, C.byref(attachment))
        require(attachment.value >= 0x8CE0, "no read attachment")
        query = self.fn("glGetFramebufferAttachmentParameteriv", "uuup")
        kind, name, saved = I(), I(), I()
        query(target, attachment.value, 0x8CD0, C.byref(kind))
        if kind.value == 0x1702:  # GL_TEXTURE
            slots = self.attachments_2d.get(U(fbo.value).value, {})
            levels = slots.get(attachment.value, {})
            level = I()
            query(target, attachment.value, 0x8CD2, C.byref(level))
            if level.value in levels:
                width, height = levels[level.value]
                require(0 < width <= 4096 and 0 < height <= 4096, "texture attachment size")
                return width, height
        if kind.value != 0x8D41:
            return self.width, self.height
        query(target, attachment.value, 0x8CD1, C.byref(name))
        get(0x8CA7, C.byref(saved))
        bind = self.fn("glBindRenderbuffer", "uu")
        size = self.fn("glGetRenderbufferParameteriv", "uup")
        width, height = I(), I()
        bind(0x8D41, name.value)
        try:
            size(0x8D41, 0x8D42, C.byref(width))
            size(0x8D41, 0x8D43, C.byref(height))
        finally:
            bind(0x8D41, saved.value)
        require(
            0 < width.value <= 4096 and 0 < height.value <= 4096,
            "invalid renderbuffer size",
        )
        return width.value, height.value

    def read(self, x=0, y=0, w=None, h=None, fmt=0x1908):
        width, height = self.color_extent()
        w = width if w is None else w
        h = height if h is None else h
        require(
            0 < w <= width - x and 0 < h <= height - y,
            "invalid RGBA8 read rectangle",
        )
        return client_pixels(self, (x, y, w, h, fmt, 0x1401), 4)

    def check(self):
        error = self.fn("glGetError", "", U)()
        require(not error, f"replayed GLES call returned error 0x{error:x}")

    def swap(self, *, readback=True):
        if readback:
            data = self.read()
        else:
            # client_pixels normally checks for GL errors before the swap.
            self.check()
            data = None
        require(
            self.fn("eglSwapBuffers", "pp", U)(self.display, self.surface),
            "eglSwapBuffers failed",
        )
        return data


# GLES state queried through glGetInteger64v. The driver decides how many
# components it writes, independently of the array length in the recording.
STATE64_SCALARS = frozenset({
    # Enable flags, write masks, sample coverage and transform feedback state.
    0x8D69, 0x8C89, 0x0B44, 0x8037, 0x809E, 0x80A0, 0x0C11, 0x0B90,
    0x0B71, 0x0BE2, 0x0BD0, 0x8DB9, 0x0B72, 0x80AB, 0x8DFA, 0x8E24, 0x8E23,
    # Limits, version numbers, precision and framebuffer bit depths.
    0x8D6B, 0x9111, 0x8A30, 0x8A31, 0x8A33, 0x0D50, 0x8073, 0x0D33,
    0x88FF, 0x851C, 0x84E8, 0x8824, 0x8CDF, 0x80E9, 0x80E8, 0x821D,
    0x821B, 0x821C, 0x8869, 0x8B4A, 0x8DFB, 0x8A2B, 0x9122, 0x8B4C,
    0x8B49, 0x8DFD, 0x8A2D, 0x9125, 0x8872, 0x8905, 0x8A2F, 0x8A2E,
    0x8B4B, 0x8DFC, 0x8B4D, 0x8C8A, 0x8C8B, 0x8C80, 0x8D57, 0x8904,
    0x0D52, 0x0D53, 0x0D54, 0x0D55, 0x0D56, 0x0D57, 0x8A34, 0x80A8, 0x80A9,
    # Tessellation limits, patch vertices and primitive restart support.
    0x8E72, 0x8221, 0x8E7D, 0x8E7E, 0x8E7F, 0x8E80, 0x8E81, 0x8E82,
    0x8E83, 0x8E84, 0x8E85, 0x8E86, 0x8E89, 0x8E8A, 0x886C, 0x886D,
    0x8E1E, 0x8E1F, 0x92CD, 0x92CE, 0x92D3, 0x92D4, 0x90CB, 0x90CC,
    0x90D8, 0x90D9,
    # Geometry shader limits, framebuffer layers and provoking vertex state.
    0x9123, 0x9124, 0x90CD, 0x8C29, 0x8DE0, 0x8DE1, 0x8DDF, 0x92D5,
    0x92CF, 0x8E5A, 0x8A2C, 0x90D7, 0x825E, 0x9317, 0x8A32,
    # Sample mask and shading, texture samples, vertex attributes and framebuffers.
    0x8E51, 0x8C36, 0x8C37, 0x910E, 0x910F, 0x9110, 0x8E59, 0x82D9, 0x82DA,
    0x82E5, 0x9315, 0x9316, 0x9318,
    # Vertex and fragment atomic counters, image units and storage blocks.
    0x92CC, 0x92D2, 0x90CA, 0x90D6, 0x92D0, 0x92D6, 0x90CE, 0x90DA,
    # Compute limits (work group counts and sizes require indexed queries).
    0x90EB, 0x91BB, 0x91BC, 0x8262, 0x8263, 0x8264, 0x8265, 0x91BD,
    0x90DB, 0x8266,
    # Combined resources, buffer sizes, alignment and interpolation limits.
    0x826E, 0x92DC, 0x92D8, 0x92D1, 0x92D7, 0x8F38, 0x90CF, 0x90DD,
    0x90DE, 0x90DC, 0x8F39, 0x90DF, 0x8E5E, 0x8E5F, 0x8E5D, 0x8C2B, 0x919F,
    # Debug output enable flags, message lengths, counts and group stack.
    0x92E0, 0x8242, 0x9145, 0x8243, 0x826D, 0x9143, 0x9144, 0x826C, 0x82E8,
    # Hints, rasterizer, depth, stencil, blending, pixel storage and read format.
    0x8192, 0x8B8B, 0x0B74, 0x0B45, 0x0B46, 0x0B21, 0x8038, 0x2A00,
    0x80AA, 0x0B73, 0x84FD, 0x0B91, 0x0B92, 0x0B93, 0x0B94, 0x0B95,
    0x0B96, 0x0B97, 0x0B98, 0x8800, 0x8801, 0x8802, 0x8803, 0x8CA3,
    0x8CA4, 0x8CA5, 0x80C9, 0x80CB, 0x80C8, 0x80CA, 0x8009, 0x883D, 0x9285,
    0x806E, 0x806D, 0x0CF2, 0x0CF3, 0x0CF4, 0x0CF5, 0x0D02, 0x0D03,
    0x0D04, 0x0D05, 0x84E0, 0x8B9A, 0x8B9B, 0x0C02, *range(0x8825, 0x8835),
})
STATE64_VECTORS = {
    0x92BE: 8,  # GL_PRIMITIVE_BOUNDING_BOX, two vec4 corners
    0x0C23: 4, 0x0BA2: 4, 0x0C10: 4, 0x8005: 4, 0x0C22: 4,  # masks, boxes, colors
    0x0D3A: 2, 0x0B70: 2, 0x846D: 2, 0x846E: 2,  # dimensions, depth, point, line
}
# Format arrays use the count advertised by the local implementation.
STATE64_FORMATS = {0x86A3: 0x86A2, 0x87FF: 0x87FE, 0x8DF8: 0x8DF9}
STATE64_BINDINGS = {
    0x8894: "buffers", 0x8895: "buffers", 0x8A28: "buffers", 0x88ED: "buffers",
    0x88EF: "buffers", 0x8C8F: "buffers", 0x8F36: "buffers", 0x8F37: "buffers",
    0x8E25: "feedback_objects", 0x8B8D: "objects", 0x85B5: "vaos", 0x8CA7: "rbos",
    0x8919: "samplers", 0x8069: "textures", 0x806A: "textures", 0x8C1D: "textures",
    0x8514: "textures", 0x8CA6: "fbos", 0x8CAA: "fbos",
    0x9104: "textures", 0x9105: "textures", 0x900A: "textures", 0x8C2C: "textures",
    0x8F43: "buffers", 0x92C1: "buffers", 0x90D3: "buffers", 0x90EF: "buffers",
    0x8C2A: "buffers", 0x825A: "pipelines",
}


# Indexed scalar pnames and the corresponding maximum number of slots.
INDEXED_LIMITS = {
    0x8E52: 0x8E59,  # SAMPLE_MASK_VALUE
    0x92C1: 0x92DC, 0x92C2: 0x92DC, 0x92C3: 0x92DC,  # atomic counter binding/start/size
    0x90D3: 0x90DD, 0x90D4: 0x90DD, 0x90D5: 0x90DD,  # shader storage binding/start/size
    0x8F3A: 0x8F38, 0x8F3B: 0x8F38, 0x8F3C: 0x8F38,  # image name/level/layered
    0x8F3D: 0x8F38, 0x8F3E: 0x8F38, 0x906E: 0x8F38,  # image layer/access/format
}


def query_integer64(s, c):
    pname, out, errors = s.get("IQQ")
    require(out and not errors, "invalid 64-bit state query")
    objects = STATE64_BINDINGS.get(pname)
    if pname in STATE64_FORMATS:
        count = c.binding(STATE64_FORMATS[pname])
        require(0 <= count <= 4096, "invalid GLES format count")
    elif pname in STATE64_VECTORS:
        count = STATE64_VECTORS[pname]
    else:
        require(
            objects or pname in STATE64_SCALARS or pname in STATE64_FORMATS.values(),
            f"unsupported 64-bit state query 0x{pname:x}",
        )
        count = 1
    expected = s.blob(8, count * 8)
    require(len(expected) == count * 8, "wrong 64-bit state query length")
    if pname == 0x8895:  # GL_ELEMENT_ARRAY_BUFFER_BINDING belongs to the active VAO.
        key = struct.unpack("<q", expected)[0]
        require(key == c.bindings.get(0x8893, 0), "unexpected element array buffer binding")
        if key:
            live = c.retained_elements.get(c.vao, c.buffers.get(key))
            require(live, "unknown element array buffer")
            expected = struct.pack("<q", live)
    elif objects:
        key = struct.unpack("<q", expected)[0]
        if key:
            mapping = getattr(c, objects)
            require(key in mapping, "unknown 64-bit binding")
            expected = struct.pack("<q", mapping[key])
    values = (C.c_int64 * max(1, count))()
    # A missing write must not look like a valid zero or an unchanged component.
    for i, (value,) in enumerate(struct.iter_unpack("<q", expected)):
        values[i] = ~value
    c.fn("glGetInteger64v", "up")(pname, values)
    require(bytes(values)[:len(expected)] == expected, "64-bit GLES state or limit mismatch")


# Carbon 0.17 can mix core, EXT and OES draw-buffer calls in one capture.
# They have identical argument layouts. Dispatch each through the core API.
INDEXED_ALIASES = {
    alias: core
    for core, ext, oes in (
        (0x13B, 0x19F, 0x304),  # BlendEquationSeparatei
        (0x13C, 0x1A0, 0x305),  # BlendEquationi
        (0x13D, 0x1A1, 0x306),  # BlendFuncSeparatei
        (0x13E, 0x1A2, 0x307),  # BlendFunci
        (0x13F, 0x1A3, 0x308),  # ColorMaski
        (0x144, 0x1A4, 0x32B),  # Disablei
        (0x148, 0x1A5, 0x32C),  # Enablei
        (0x156, 0x1A6, 0x32D),  # IsEnabledi
    )
    for alias in (ext, oes)
}


BASE_VERTEX_APIS = {
    0x145: "glDrawElementsBaseVertex",
    0x146: "glDrawElementsInstancedBaseVertex",
    0x147: "glDrawRangeElementsBaseVertex",
    0x1A8: "glDrawElementsBaseVertexEXT",
    0x1A9: "glDrawElementsInstancedBaseVertexEXT",
    0x1AA: "glDrawRangeElementsBaseVertexEXT",
    0x309: "glDrawElementsBaseVertexOES",
    0x30A: "glDrawElementsInstancedBaseVertexOES",
    0x30B: "glDrawRangeElementsBaseVertexOES",
}

# Shared by the recorder, draw decoder and output UID index in gles_trim.
DRAW_APIS = {
    40: "glDrawArrays",
    41: "glDrawElements",
    0xA4: "glDrawArraysInstanced",
    0xA6: "glDrawElementsInstanced",
    0xA7: "glDrawRangeElements",
    0xFE: "glDrawArraysIndirect",
    0xFF: "glDrawElementsIndirect",
    **BASE_VERTEX_APIS,
}
RANGED_DRAWS = frozenset((0xA7, 0x147, 0x1AA, 0x30B))
INSTANCED_DRAWS = frozenset((0xA4, 0xA6, 0x146, 0x1A9, 0x30A))


def direct_draw_probe_error(op, mode, count, kind=None, instances=1, base=0, first=0, lower=0, upper=1):
    """Only the direct draws in the vertex_array negative probes. Counts are signed."""
    indexed = op not in (40, 0xA4)
    require(op in DRAW_APIS and op not in (0xFE, 0xFF) and first == 0
            and base == int(op in BASE_VERTEX_APIS), "unexpected direct draw probe")
    if base and (mode, count, kind, instances, lower, upper) == (4, 1, 0x1405, 1, 0, 1):
        return 0x502  # Playback must also verify the live geometry input primitive.
    normal = 0x1401 if indexed else None
    if op in (0x145, 0x1A8, 0x309):
        normal = 0x1405
    require(mode in (0, 0xFFFFFFFF) or (not base and mode == 4), "unexpected direct draw mode")
    if mode == 0xFFFFFFFF or kind != normal:
        invalid = kind == normal if mode == 0xFFFFFFFF else indexed and kind in (0xFFFFFFFF, 0x1406)
        require(invalid and (lower, upper, count, instances) == (0, 1, 1, 1), "invalid draw enum probe")
        return 0x500
    if (lower, upper) != (0, 1):
        require(op in RANGED_DRAWS and (lower, upper, count, instances) == (1, 0, 1, 1),
                "invalid draw range probe")
        return 0x501
    if (count, instances) == (1, 1):
        return 0x506  # Only with a confirmed incomplete draw framebuffer.
    require((count, instances) == (-1, 1) or
            (op in INSTANCED_DRAWS and instances == -1 and count == (11 if indexed else 1)),
            "invalid draw count probe")
    return 0x501


# ES 3.2 texture buffers use sized single-, two-, three- and four-channel
# formats. Three-channel buffers allow only the 32-bit component formats.
TEXTURE_BUFFER_FORMATS = frozenset({
    0x8229, 0x822B, *range(0x822D, 0x823D),  # R, RG
    0x8815, 0x8D83, 0x8D71,                 # RGB
    0x8058, 0x881A, 0x8814, 0x8D8E, 0x8D88, 0x8D82, 0x8D7C, 0x8D76, 0x8D70,
})
TEXTURE_BUFFER_QUERIES = (0x8C2D, 0x919D, 0x919E)  # data store binding, offset, size

TEXTURE_LEVEL_QUERIES = frozenset((
    0x9106, 0x9107,  # samples, fixed sample locations
    0x1000, 0x1001, 0x8071, 0x1003, 0x86A1,  # width, height, depth, format, compressed
    *range(0x805C, 0x8060), 0x884A, 0x88F1, 0x8C3F,  # component sizes
    *range(0x8C10, 0x8C14), 0x8C16,  # RGBA and depth component types
    *TEXTURE_BUFFER_QUERIES,
))


def texture_level_query(target, level, pname):
    if pname not in TEXTURE_LEVEL_QUERIES:
        return False
    if target in (0x8C2A, 0x9100, 0x9102):  # buffer, multisample and multisample array
        return level == 0
    return (target in (0x0DE1, 0x806F, 0x8C1A, 0x9009) or 0x8515 <= target <= 0x851A) and 0 <= level <= 14


TEXTURE_QUERIES = {
    0x48: ("glGetTexParameterfv", F), 0x49: ("glGetTexParameteriv", I),
    0x215: ("glGetTexParameterIiv", I), 0x216: ("glGetTexParameterIuiv", U),
}
# These parameters return one enum, even for the float API.
TEXTURE_QUERY_VALUES = {
    0x90EA: (0x1902, 0x1901),  # DEPTH_STENCIL_TEXTURE_MODE
    0x8A48: (0x8A49, 0x8A4A),  # TEXTURE_SRGB_DECODE_EXT
    0x2800: (0x2600, 0x2601),  # MAG_FILTER
    0x2801: (0x2600, 0x2601, 0x2700, 0x2701, 0x2702, 0x2703),  # MIN_FILTER
    0x2802: (0x2901, 0x812F, 0x8370, 0x812D),  # WRAP_S
    0x2803: (0x2901, 0x812F, 0x8370, 0x812D),  # WRAP_T
}
# Replay also sees ES 3 state outside the recorder's GLES2 query probes.
TEXTURE_SWIZZLES = range(0x8E42, 0x8E46)  # SWIZZLE_R through SWIZZLE_A
MULTISAMPLE_TEXTURE_QUERIES = (0x90EA, 0x813C, 0x813D, 0x82DF, 0x912F, *TEXTURE_SWIZZLES)
TEXTURE_STATE_VALUES = {
    **TEXTURE_QUERY_VALUES,
    0x8072: TEXTURE_QUERY_VALUES[0x2802],  # WRAP_R
    0x884C: (0, 0x884E),  # COMPARE_MODE
    0x884D: tuple(range(0x200, 0x208)),  # COMPARE_FUNC
    0x912F: (0, 1),  # IMMUTABLE_FORMAT
    **dict.fromkeys(TEXTURE_SWIZZLES, (0, 1, 0x1903, 0x1904, 0x1905, 0x1906)),
}


def valid_texture_state(target, pname, value):
    if pname in (0x813A, 0x813B):  # MIN_LOD, MAX_LOD can be fractional or negative.
        return math.isfinite(value)
    if pname in (0x813C, 0x813D, 0x82DF):  # BASE_LEVEL, MAX_LEVEL, IMMUTABLE_LEVELS
        if not (0 <= value <= 0x7FFFFFFF and value == int(value)):
            return False
        if target in (0x9100, 0x9102):
            if pname == 0x813C:
                return value == 0
            if pname == 0x82DF:
                return value <= 1
        return True
    return value in TEXTURE_STATE_VALUES.get(pname, ())


# Samples, width, height, internal format and the six component sizes.
RENDERBUFFER_QUERIES = frozenset((0x8CAB, 0x8D42, 0x8D43, 0x8D44, *range(0x8D50, 0x8D56)))


TEXTURE_PARAMETERS = {
    106: ("glTexParameterf", "f"), 107: ("glTexParameterfv", "f"),
    108: ("glTexParameteri", "i"), 109: ("glTexParameteriv", "i"),
    0x219: ("glTexParameterIiv", "i"), 0x21A: ("glTexParameterIuiv", "I"),
}


def texture_parameter_error(op, target, pname, value):
    """Recognize the invalid arguments exercised by the negative GLES probes."""
    if not target or not pname:
        return 0x500
    if target in (0x9100, 0x9102):  # Multisample textures have only level zero.
        if pname == 0x813C and value > 0:
            return 0x502
        if pname in (0x1004, 0x2800, 0x2801, 0x2802, 0x2803, 0x8072,
                     0x813A, 0x813B, 0x884C, 0x884D):
            return 0x500
    if target == 0xDE1:
        if pname in (0x813C, 0x813D) and value < 0:
            return 0x501
        if pname == 0x1004 and op in (106, 108):  # Border color requires a vector.
            return 0x500
        if value == (0x1100 if op == 0x21A else -1) and pname in (
            0x90EA, 0x884C, 0x884D, 0x2800, 0x2801, 0x2802, 0x2803, 0x8072,
            0x8E42, 0x8E43, 0x8E44, 0x8E45, 0x8A48,
        ):
            return 0x500
    return 0


# Scalar entries. GLboolean parameters occupy a packed, padded byte array.
SCALAR = {
    0: ("ActiveTexture", "u"),
    0x35: ("GenerateMipmap", "u"),
    0xA8: ("EndQuery", "u"),
    0x8F: ("BeginTransformFeedback", "u"),
    0xA9: ("EndTransformFeedback", ""),
    0xD0: ("PauseTransformFeedback", ""),
    0xD5: ("ResumeTransformFeedback", ""),
    0x84: ("VertexAttrib1f", "uf"),
    0x86: ("VertexAttrib2f", "uff"),
    0x88: ("VertexAttrib3f", "ufff"),
    7: ("BlendColor", "ffff"),
    8: ("BlendEquation", "u"),
    9: ("BlendEquationSeparate", "uu"),
    10: ("BlendFunc", "uu"),
    11: ("BlendFuncSeparate", "uuuu"),
    15: ("Clear", "u"),
    16: ("ClearColor", "ffff"),
    17: ("ClearDepthf", "f"),
    18: ("ClearStencil", "i"),
    19: ("ColorMask", "bbbb"),
    0x18B: ("ClipControlEXT", "uu"),
    27: ("CullFace", "u"),
    34: ("DepthFunc", "u"),
    35: ("DepthMask", "b"),
    36: ("DepthRangef", "ff"),
    38: ("Disable", "u"),
    39: ("DisableVertexAttribArray", "u"),
    42: ("Enable", "u"),
    43: ("EnableVertexAttribArray", "u"),
    44: ("Finish", ""),
    45: ("Flush", ""),
    48: ("FrontFace", "u"),
    80: ("Hint", "uu"),
    88: ("LineWidth", "f"),
    90: ("PixelStorei", "ui"),
    91: ("PolygonOffset", "ff"),
    96: ("Scissor", "iiii"),
    99: ("StencilFunc", "uiu"),
    100: ("StencilFuncSeparate", "uuiu"),
    101: ("StencilMask", "u"),
    102: ("StencilMaskSeparate", "uu"),
    103: ("StencilOp", "uuu"),
    104: ("StencilOpSeparate", "uuuu"),
    141: ("Viewport", "iiii"),
    95: ("SampleCoverage", "fb"),
    138: ("VertexAttrib4f", "uffff"),
    0x132: ("SampleMaski", "uu"),
    0x313: ("MinSampleShading", "f"),
    0xEF: ("VertexAttribDivisor", "uu"),
    0xF0: ("VertexAttribI4i", "uiiii"),
    0xF2: ("VertexAttribI4ui", "uuuuu"),
    0x13A: ("BlendBarrier", ""),
    0x23C: ("BlendBarrierKHR", ""),
    0x144: ("Disablei", "uu"),
    0x148: ("Enablei", "uu"),
    0x13B: ("BlendEquationSeparatei", "uuu"),
    0x13C: ("BlendEquationi", "uu"),
    0x13D: ("BlendFuncSeparatei", "uuuuu"),
    0x13E: ("BlendFunci", "uuu"),
    0x1D3: ("PrimitiveBoundingBox", "ffffffff"),
    0x212: ("PatchParameteri", "ui"),
}


# Number of leading enum arguments after the optional draw buffer index.
# Stencil reference values and masks may legally have all bits set.
_RASTER_ENUMS = {
    27: 1, 34: 1, 48: 1,  # CullFace, DepthFunc, FrontFace
    99: 1, 100: 2, 102: 1, 103: 3, 104: 4,  # StencilFunc, MaskSeparate and Op
    8: 1, 9: 2, 10: 2, 11: 4,  # BlendEquation and BlendFunc
    0x13B: 2, 0x13C: 1, 0x13D: 4, 0x13E: 2,
}
RASTER_OPS = frozenset(_RASTER_ENUMS) | {88, 96, 141}


def raster_error(op, args, max_draw_buffers):
    """Match rejected scalar state calls before letting them reach the driver."""
    if op in (96, 141):  # Scissor / Viewport: negative origins are legal.
        return 0x501 if min(args[2:]) < 0 else 0
    if op == 88:
        return 0x501 if args[0] <= 0 else 0
    if op not in _RASTER_ENUMS:
        return 0
    if 0x13B <= op <= 0x13E:
        index, *args = args
        if index:
            # Only playback has a live GL_MAX_DRAW_BUFFERS to check.
            if max_draw_buffers is not None and not (0 < max_draw_buffers <= index):
                return 0
            return 0x501 if 0xFFFFFFFF not in args else 0
    return 0x500 if 0xFFFFFFFF in args[:_RASTER_ENUMS[op]] else 0


def attrib_format_result(op, index, size, kind, norm, offset, client, vao, limit, relative):
    """Recognize the ES 3.1 pointer/format probes against the actual VAO and limits."""
    require(limit > 1 and relative > 0 and norm == int(op == 0x8C), "invalid attribute probe state")
    packed = kind in (0x8D9F, 0x8368)
    if op in (0x8C, 0xF4):
        if client:
            require(vao and (index, size, kind, offset) == (0, 1, 0x1400, 0),
                    "invalid non-VBO attribute probe")
            return 0x502
        require(not vao, "unexpected pointer probe VAO")
        if not index and not offset:
            if (kind, size) == (0, 1) or (op == 0xF4 and packed and size == 4):
                return 0x500
            if op == 0x8C and packed and size in (2, 4):
                return 0x502 if size == 2 else 0
        if kind == 0x1400 and (index, size, offset) in ((limit, 1, 0), (0, 0, 0), (0, 1, -1)):
            return 0x501
    elif op in (0x137, 0x138) and not client:
        typ, rel, invalid = (0x1406, relative, 1) if op == 0x137 else (0x1404, 0, 0x1406)
        if vao and kind == typ and (index, size, offset) in (
                (limit, 4, rel), (1, 0, rel), (1, 4, relative + 1)):
            return 0x501
        if index == 1 and not offset:
            if vao and size == 4 and kind == invalid:
                return 0x500
            if (not vao and size == 4 and kind == typ) or (vao and op == 0x137 and packed and size == 3):
                return 0x502
    raise ValueError("unexpected vertex attribute probe")


def attribute_bytes(components, typ):
    if typ in (0x8D9F, 0x8368):  # INT / UNSIGNED_INT_2_10_10_10_REV
        require(components == 4, "packed vertex attribute needs four components")
        return 4
    size = {
        0x1400: 1,
        0x1401: 1,
        0x1402: 2,
        0x1403: 2,
        0x1404: 4,
        0x1405: 4,
        0x1406: 4,
        0x140B: 2,
        0x140C: 4,
    }.get(typ)
    require(size, "unsupported attribute type")
    return size * components


def vertex_query_error(op, index, pname, limit):
    if limit > 0 and op in (0x4D, 0x4E, 0x4F, 0xC6, 0xC7):
        if index == 0 and pname == 0xFFFFFFFF:
            return 0x500
        if index == limit and pname == (0x8645 if op == 0x4D else 0x8622):
            return 0x501
    return None


def state_query_error(op, args):
    """Validate each negative output query before using a local destination."""
    bad = 0xFFFFFFFF
    if op == 0xBA:  # glGetInternalformativ, bounded to the CTS output capacity
        target, fmt, pname, size = args
        if (target, fmt, pname, size) == (0x8D41, 0x8058, 0x9380, -1):
            return 0x501
        if size == 16 and (target, fmt, pname) in (
            (0x8D41, 0x8058, bad), (0x8D41, 0x9274, 0x9380),
            (bad, 0x8058, 0x9380), (0x8D40, 0x8058, 0x9380), (0xDE1, 0x8058, 0x9380),
        ):
            return 0x500
    elif op == 0xBD and args in ((0x8C2F, bad), (bad, 0x8865), (bad, bad)):
        return 0x500
    elif op == 0xBC:
        key, pname = args
        if key and pname == 0x8867:  # GL_QUERY_RESULT_AVAILABLE for unused or active query
            return 0x502
        if key not in (0, bad) and pname == bad:
            return 0x500
    elif op == 0xC1:
        key, pname, size = args
        if key and pname == bad and size == 32:
            return 0x500
        if pname == 0x9112 and size == (-1 if key else 32):
            return 0x501
    raise ValueError("unexpected rejected GLES state query")


def sync_probe_error(op, key, flags, timeout):
    """Only dEQP negative commands. No live fence may enter a blocking wait."""
    ignored = (1 << 64) - 1
    if op == 0xAA and not timeout:
        if (key, flags) == (0xFFFFFFFF, 0):
            return 0x500
        if (key, flags) == (0x9117, 0x10):
            return 0x501
    if op == 0xF5 and ((not key and (flags, timeout) == (0, ignored))
                       or (key and (flags, timeout) in ((0x10, ignored), (0, 0)))):
        return 0x501
    if op == 0x9A and timeout == 10000 and flags == (4 if key else 0):
        return 0x501
    if op == 0xA1 and not flags and not timeout and key in (0, 1):
        return 0x501 if key else 0
    raise ValueError("unexpected sync probe")


# These CTS negative queries first look up a specific active vec4. The
# unsigned robust variant intentionally uses the signed integer uniform.
UNIFORM_QUERIES = {
    0x4B: ("Uniformfv", b"vUnif_vec4"), 0x4C: ("Uniformiv", b"fUnif_ivec4"),
    0xC5: ("Uniformuiv", b"fUnif_uvec4"), 0x24A: ("nUniformfv", b"vUnif_vec4"),
    0x24B: ("nUniformiv", b"fUnif_ivec4"), 0x24C: ("nUniformuiv", b"fUnif_ivec4"),
}


def uniform_query_error(op, program, location, size, active, names):
    """Reject only the known invalid-program, location and short-buffer probes."""
    name, uniform = UNIFORM_QUERIES[op]
    robust = name.startswith("n")
    require(active and program and (robust or size == 0), "invalid uniform probe program or size")
    if location == -1:
        require(program == active, "invalid uniform probe location")
    else:
        require(location >= 0 and names.get((active, location)) == uniform, "unknown uniform probe location")
        if program == active:
            require(robust and size in (-1, 0), "unexpected active uniform query")
            return 0x502
    require(not robust or 16 <= size <= 4096, "invalid uniform probe capacity")
    return 0x501 if program == 0xFFFFFFFF else 0x502


# Rejected shader queries have no output array after the error. Require
# the actual program/shader type as well as the original object's token.
SHADER_STATE_QUERIES = {
    0x38: "glGetAttachedShaders", 0x40: "glGetProgramInfoLog", 0x41: "glGetProgramiv",
    0x43: "glGetShaderInfoLog", 0x44: "glGetShaderPrecisionFormat",
    0x45: "glGetShaderSource", 0x46: "glGetShaderiv",
}


def shader_state_error(op, key, arg, kind):
    """kind is 1 for a shader, 2 for a program, 0 for a non-object."""
    invalid = 0xFFFFFFFF
    if op not in SHADER_STATE_QUERIES:
        return None
    if op == 0x44:
        if not kind and (key, arg) in ((invalid, 0x8DF1), (0x8B31, invalid), (invalid, invalid)):
            return 0x500
        return None
    if not key or kind not in (0, 1, 2) or (key == invalid) != (kind == 0):
        return None
    target = 2 if op in (0x38, 0x40, 0x41) else 1
    if kind == target:
        if arg != invalid:
            return None
        return 0x500 if op in (0x41, 0x46) else 0x501
    # Require a valid pname or the bounded capacity used by this query.
    if arg != {0x41: 0x8B82, 0x46: 0x8B4F, 0x43: 128}.get(op, 1):
        return None
    return 0x502 if kind else 0x501


class Player:
    def __init__(self, path, *, final_swap=None):
        self.s = Stream(path)
        self.ctx = Context()
        self.configs = {}
        self.surfaces = {}
        self.contexts = {}
        self.current = 0
        self.final_swap = final_swap
        self.swap_count = 0
        self.swaps = []
        self.readbacks = []
        self.image_reads = []
        self.read_format = None
        self.read_rects = []
        self.dispatched = False
        self.ssbo = []
        self.buffer_initial = None
        self.buffer_upload = None
        self.indirect_errors = 0
        self.typed_rects = []
        self.typed_formats = set()
        self.mixed = False
        self.feedback_bytes = 0

    def egl(self, op):
        s = self.s
        if op == 0x20005:
            s.manifest(False)
        elif op == 0x20004:
            _, key = s.get("QQ")
            self.configs[key] = s.attrs(False)
        elif op == 12:  # eglGetDisplay
            s.take(20)
        elif op == 14:  # eglGetProcAddress
            if s.get("Q"):
                s.blob()
            s.take(12)
        elif op == 15:  # eglInitialize
            _, a, b = s.get("QQQ")
            s.take(8 + 4 * bool(a) + 4 * bool(b))
        elif op in (0, 9):  # eglChooseConfig or eglGetConfigs
            s.take(8)
            if not op:
                s.attrs()
            out, _, count = s.get("QIQ")
            s.take(8)
            if out:
                s.blob(8)
            if count:
                s.take(4)
        elif op in (2, 3):
            _, config = s.get("QQ")
            if op == 2:
                require(s.get("Q") == 0, "shared GLES contexts unsupported")
            attrs = s.attrs()
            status, key = s.get("IQ")
            if op == 2 and status == 0x3009 and not key:
                return  # dEQP probes a newer GLES version before retrying.
            require(status == 0x3000, "EGL creation error")
            require(key, "failed EGL resource creation")
            if op == 3:
                self.surfaces[key] = (
                    attrs.get(0x3057, 0),
                    attrs.get(0x3056, 0),
                    config,
                )
            else:
                self.contexts[key] = attrs.get(0x3098, 1)
        elif op == 16:  # eglMakeCurrent
            _, draw, read, ctx = s.get("QQQQ")
            s.tag(0x3000)
            s.tag(1)
            if draw:
                require(
                    draw == read and draw in self.surfaces and ctx in self.contexts,
                    "unknown EGL surface or context",
                )
                if not self.ctx.context:
                    w, h, cfg = self.surfaces[draw]
                    self.ctx.start(w, h, self.contexts[ctx], self.configs.get(cfg, {}))
            self.current = draw
        elif op == 20:
            _, surface = s.get("QQ")
            s.tag(0x3000)
            s.tag(1)
            require(self.current and surface == self.current, "invalid EGL swap target")
            self.swap_count += 1
            if self.final_swap is not None and self.swap_count != self.final_swap:
                self.ctx.swap(readback=False)
                return
            require(
                # Sixty full-HD RGBA8 frames occupy about 475 MiB.
                sum(map(len, self.swaps)) + self.ctx.width * self.ctx.height * 4
                <= 512 << 20,
                "too many frames",
            )
            self.swaps.append(self.ctx.swap())
        elif op in (6, 7):
            s.take(8)
            handle = s.get("Q")
            s.take(8)
            if op == 6 and self.ctx.context:
                require(
                    self.ctx.pack_read is None,
                    "missing matching PBO control readback or unmap",
                )
                self.ctx.close()
                self.ctx = Context()
            (self.contexts if op == 6 else self.surfaces).pop(handle, None)
        elif op in (8, 17, 19):
            s.take(20)
            out = s.get("Q")
            s.take(8)
            if out:
                if op == 17:
                    s.blob(4)
                else:
                    s.take(4)
        elif op == 18:  # eglQueryString
            s.take(16)
            if s.get("Q"):
                s.blob()
        elif op in (10, 33, 11, 13, 21, 27, 28, 31):
            s.take({10: 12, 33: 12, 11: 16, 13: 8, 21: 16, 27: 20, 28: 12, 31: 8}[op])
        else:
            raise ValueError(f"unhandled EGL opcode 0x{op:x}")

    def pack_pixels(self, layout):
        c = self.ctx
        x, y, w, h, fmt, typ = layout
        if (fmt, typ) == (0x1908, 0x1401):
            unit = 4
        elif (fmt, typ) in TYPED_PIXELS:
            require(w <= 1024 and h <= 1024, "oversized typed PBO readback")
            unit = TYPED_PIXELS[fmt, typ][0]
        else:
            raise ValueError("unsupported PBO readback format")
        require(c.pack_read is None and not c.mapped, "overlapping PBO readbacks")
        width, height = c.color_extent()
        require(
            0 < w <= width - x and 0 < h <= height - y, "invalid PBO read rectangle"
        )
        key = c.bindings[0x88EB]
        packing = pixel_pack(c, w, h, unit)
        require(
            packing.extent <= min(c.buffer_sizes.get(key, 0), 16 << 20),
            "PBO storage bounds",
        )
        target = (c.binding(0x8CAA), c.binding(0x0C02))
        c.pack_read = PackRead(key, layout, target, packing)
        c.fn("glReadPixels", "iiiiuup")(*layout, None)

    def compare_pack(self, layout, raw):
        c = self.ctx
        pending = c.pack_read
        if pending is None:
            return
        require(
            pending.data is not None and not pending.compared,
            "missing or duplicate PBO map",
        )
        require(
            layout == pending.layout
            and pending.target == (c.binding(0x8CAA), c.binding(0x0C02)),
            "PBO control geometry, format or read target differs",
        )
        require(raw == pending.data, "mapped PBO and direct readback differ")
        pending.compared = True
        if pending.unmapped:
            c.pack_read = None

    def gl(self, op):
        op = INDEXED_ALIASES.get(op, op)
        # GLES 3 core VAO calls share their wire layout with the OES entries.
        if op in (0x94, 0xA3, 0xB0):
            op = {0x94: 0x327, 0xA3: 0x328, 0xB0: 0x329}[op]
        s, c = self.s, self.ctx
        if op == 0x20003:
            s.manifest(True)
            return
        require(self.current and c.context, "GLES command outside context")
        if op in ACTIVE_PROBES and rejected_active_query(self, op):
            return
        if op in STATE_CALLS and replay_state_error(self, op):
            return
        if op in SHADER_STATE_QUERIES and self.rejected_shader_query(op):
            return
        if op in (1, 20, 26, 30, 32, 37, 89, 97, 98, 130, 131, 0xD2) and self.rejected_shader_call(op):
            return
        if op in SCALAR:
            name, fmt = SCALAR[op]
            if fmt.startswith("b"):
                args = s.take(4)[: len(fmt)]
            else:
                args = [s.get(t if t in ("i", "f") else "I") for t in fmt]
            errors = s.get("Q")
            if errors and op in (0x84, 0x86, 0x88, 0x8A, 0xF0, 0xF2):
                self.rejected_attrib_value("gl" + name, fmt, args, errors)
                return
            if errors and op == 0xA8:
                target = args[0]
                require(errors == 1 and target in (0xFFFFFFFF, 0x8C2F, 0x8C88), "recorded glEndQuery error")
                if target == 0x8C2F and s.data[s.pos + 4:s.pos + 8] != struct.pack("<I", 0x0200003C):
                    # Lifetime traces can end a deleted active query without an explicit glGetError.
                    require(s.get() == 0x502, "recorded glEndQuery error")
                    self.buffer_probe_error("glEndQuery", fmt, args, 0x502)
                else:
                    self.probe_error_query("glEndQuery", fmt, args, 0x500 if target == 0xFFFFFFFF else 0x502)
                return
            if errors and op in RASTER_OPS:
                limit = c.binding(0x8824) if 0x13B <= op <= 0x13E else None
                expected = raster_error(op, args, limit)
                require(errors == 1 and expected, f"invalid gl{name} error")
                self.probe_error_query("gl" + name, fmt, args, expected)
                return
            if errors and op in (0x8F, 0xA9, 0xD0, 0xD5):
                require(errors == 1, "invalid transform feedback error count")
                self.rejected_feedback(op, "gl" + name, fmt, args)
                return
            if errors and op == 0x212:  # glPatchParameteri
                pname, value = args
                require(errors == 1, "invalid patch parameter error count")
                if pname == 0xFFFFFFFF and value == 1:
                    expected = 0x500
                else:
                    # dEQP probes zero and one past the live GL_MAX_PATCH_VERTICES.
                    require(pname == 0x8E72 and
                            (value == 0 or (value > 1 and value == c.binding(0x8E7D) + 1)),
                            "invalid patch vertex count probe")
                    expected = 0x501
                self.probe_error_query("glPatchParameteri", fmt, args, expected)
                return
            if errors and op in (0, 0x35, 90):
                # A failed pixel-store call must leave the unpack state intact.
                expected = s.get()
                key = args[0]
                if op == 0:
                    valid = expected == 0x500 and (
                        key == 0xFFFFFFFF or key == 0x84C0 + c.binding(0x8B4D))
                elif op == 0x35:
                    valid = (key == 0 and expected == 0x500) or (
                        key in (0xDE1, 0x8513) and expected == 0x502)
                else:
                    offset = key in (0xD02, 0xD03, 0xD04, 0xCF2, 0xCF3, 0xCF4, 0x806D, 0x806E)
                    alignment = key in (0xD05, 0xCF5)
                    valid = (key == 0 and expected == 0x500) or (expected == 0x501 and (
                        (offset and args[1] < 0) or (alignment and args[1] not in (1, 2, 4, 8))))
                require(errors == 1 and valid, f"invalid gl{name} error")
                self.buffer_probe_error("gl" + name, fmt, args, expected)
                return
            if errors and op in (39, 43, 0xEF):
                require(errors == 1 and 0 < c.binding(0x8869) <= args[0], "invalid vertex array index error")
                self.probe_error_query("gl" + name, fmt, args, 0x501)
                return
            if op == 0xEF:
                c.divisors[args[0]] = args[1]
            if op == 90 and args[0] == 0xCF5:
                require(args[1] in (1, 2, 4, 8), "invalid unpack alignment")
                c.unpack_alignment = args[1]
            if op == 90:
                if args[0] in (0xD02, 0xD03, 0xD04):
                    require(
                        0 <= args[1] <= 16 << 20 and (not args[1] or c.es3),
                        "invalid pack parameter",
                    )
                if args[0] == 0xD05:
                    require(args[1] in (1, 2, 4, 8), "invalid pack alignment")
                if args[0] in (0xCF2, 0xCF3, 0xCF4, 0x806D, 0x806E):
                    require(args[1] >= 0 and (not args[1] or c.es3), "invalid unpack parameter")
                    if args[1]:
                        c.unpack_offsets.add(args[0])
                    else:
                        c.unpack_offsets.discard(args[0])
            if op in (38, 42) and args[0] == 0x8D69:
                c.restart = op == 42
            if op == 43:
                c.enabled.add(args[0])
            if op == 39:
                c.enabled.discard(args[0])
            c.fn("gl" + name, fmt)(*args)
            if errors:
                expected = s.get()
                # The EXT error tests deliberately issue invalid clip modes.
                invalid_clip = op == 0x18B and expected == 0x500
                invalid_clear = op == 15 and args[0] & ~0x4500 and expected == 0x501
                if errors != 1 or not (invalid_clip or invalid_clear):
                    raise ValueError(f"recorded gl{name} error 0x{expected:x}")
                require(
                    c.fn("glGetError", "", U)() == expected,
                    f"gl{name} error mismatch",
                )
            elif op == 19:  # glColorMask applies to every draw buffer.
                c.color_mask = bytes(map(bool, args))
                c.indexed_color_masks.clear()
        elif op in (0x328, 0x329):
            count, pointer = s.get("IQ")
            if count == 0xFFFFFFFF:
                generate = op == 0x329
                require(bool(pointer) == generate and s.get("Q") == 1, "invalid negative vertex array count")
                fn = "glGenVertexArrays" if generate else "glDeleteVertexArrays"
                self.probe_error_query(fn, "ip", (-1, C.byref(U()) if generate else None), 0x501)
                return
            require(pointer and 1 <= count <= 64, "invalid vertex array count")
            if op == 0x329:
                s.take(8)
            names = s.blob(4, 256)
            require(len(names) == 4 * count, "invalid vertex array names")
            ids = struct.unpack("<" + "I" * count, names)
            if op == 0x329:
                values = (U * count)()
                c.fn("glGenVertexArrays", "ip")(count, values)
                c.vaos.update(zip(ids, values, strict=True))
            else:
                s.take(8)
                values = (U * count)(*(c.vaos.pop(n, 0) for n in ids))
                c.fn("glDeleteVertexArrays", "ip")(count, values)
                if c.vao and c.vao in ids:
                    c.bind_array(0)
                for key in ids:
                    if not key:  # Deleting name zero must not reset the default VAO.
                        continue
                    c.vertex_state.pop(key, None)
                    c.retained_elements.pop(key, None)
                    c.split_vaos.discard(key)
        elif op in (
            0xDB,
            0xDC,
            0x21E,
            0x21F,
            0x133,
            0x165,
            0x325,
            0x6E,
            0x2F,
            0x2E,
            0x1AF,
            0x5E,
            14,
            0xDA,
            0xDD,
            105,
            0x15,
            0x16,
            0x9B,
            0x9C,
            0xAC,
            0xD4,
        ):
            self.image(op)
        elif op == 0xE7:
            self.program_binding(op)
        elif op == 0x109:
            self.resource_query(op)
        elif op in (0x39, 0x4A, 0xB6):
            program, token = s.get("IQ")
            require(
                program in c.objects and token, "unknown program for uniform location"
            )
            raw = s.blob(limit=4096)
            name = C.create_string_buffer(raw)
            errors = s.get("Q")
            if op == 0xB6:
                require(errors == 1 and raw == b"gl_FragColor" and s.get("Ii") == (0x502, -1)
                        and s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                        "invalid rejected fragment data location")
                c.check()
                actual = c.fn("glGetFragDataLocation", "up", I)(c.objects[program], name)
                require(c.fn("glGetError", "", U)() == 0x502 and actual == -1,
                        "fragment data location error mismatch")
                return
            if errors:
                code, loc = s.get("II")
                require(errors == 1 and code in (0x501, 0x502) and raw == b"test" and loc == 0xFFFFFFFF
                        and s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, code),
                        "invalid recorded location error")
                fn = "glGetAttribLocation" if op == 0x39 else "glGetUniformLocation"
                c.check()
                actual = c.fn(fn, "up", I)(c.objects[program], name)
                require(c.fn("glGetError", "", U)() == code and actual == -1,
                        "shader location error mismatch")
                return
            loc = s.get()
            if op == 0x39:
                actual = c.fn("glGetAttribLocation", "up", I)(c.objects[program], name)
                require(actual == I(loc).value, "different shader attribute location")
            else:
                actual = c.fn("glGetUniformLocation", "up", I)(c.objects[program], name)
                # A recorded -1 is a no-op even if this driver found a slot.
                if loc != 0xFFFFFFFF:
                    c.uniform_names[program, loc] = name.value
                    c.uniform_locations[program, loc] = actual
        elif 0x111 <= op <= 0x131:
            self.program_uniform(op)
        elif op in (0x6F, 0x73, 0x77, 0x7B, 0x71, 0x75, 0x79, 0x7D, 0xDF, 0xE1, 0xE3, 0xE5):
            loc = s.get()
            if op >= 0xDF:
                n, kind = (op - 0xDF) // 2 + 1, "ui"
            else:
                n, kind = (op - 0x6F) // 4 + 1, "i" if (op - 0x6F) & 2 else "f"
            data = s.take(n * 4)
            values = struct.unpack("<" + ("I" if kind == "ui" else kind) * n, data)
            errors = s.get("Q")
            name, fmt = f"glUniform{n}{kind}", "i" + ("u" if kind == "ui" else kind) * n
            if errors:
                self.rejected_uniform(errors, loc, name, fmt, values, data)
                return
            program, location = c.uniform_target(loc)
            c.fn(name, fmt)(location, *values)
            c.remember_uniform(program, location, kind, data)
        elif op in (
            0x70,
            0x74,
            0x78,
            0x7C,
            0x72,
            0x76,
            0x7A,
            0x7E,
            0xE0,
            0xE2,
            0xE4,
            0xE6,
        ):
            if op >= 0xE0:
                components, kind = (op - 0xE0) // 2 + 1, "ui"
            else:
                components, kind = (op - 0x70) // 4 + 1, "i" if op & 2 else "f"
            loc, count, token = s.get("IIQ")
            require(token and count <= 4096, "unsupported GL uniform count")
            data = s.blob(4, 65536)
            require(len(data) == count * 4 * components, "GL uniform array length")
            errors = s.get("Q")
            name, args = f"glUniform{components}{kind}v", (count, C.create_string_buffer(data))
            if errors:
                self.rejected_uniform(errors, loc, name, "iip", args, data, count)
                return
            program, location = c.uniform_target(loc)
            c.fn(name, "iip")(location, *args)
            c.remember_uniform(program, location, kind, data, count)
        elif op in (0x7F, 0x80, 0x81, 0xE8, 0xE9, 0xEA, 0xEB, 0xEC, 0xED):
            dims = {
                0x7F: (2, 2),
                0x80: (3, 3),
                0x81: (4, 4),
                0xE8: (2, 3),
                0xE9: (2, 4),
                0xEA: (3, 2),
                0xEB: (3, 4),
                0xEC: (4, 2),
                0xED: (4, 3),
            }
            columns, rows = dims[op]
            loc, count, transpose, token = s.get("IIIQ")
            require(
                token and count <= 1024 and transpose in (0, 1),
                "unsupported GL matrix count or transpose",
            )
            data = s.blob(4, 65536)
            require(len(data) == columns * rows * count * 4, "GL matrix array length")
            dim = str(rows) if columns == rows else f"{columns}x{rows}"
            errors = s.get("Q")
            name, args = f"glUniformMatrix{dim}fv", (count, transpose, C.create_string_buffer(data))
            if errors:
                require(not transpose, "unexpected rejected matrix transpose")
                self.rejected_uniform(errors, loc, name, "iibp", args, data, count)
                return
            program, location = c.uniform_target(loc)
            c.fn(name, "iibp")(location, *args)
            c.remember_uniform(program, location, "f", data, count, columns if transpose else 0)
        elif op in (0xAA, 0xF5, 0x9A, 0xA1):
            self.sync(op)
        elif op == 0x10F:
            c.fn("glMemoryBarrier", "u")(s.get())
            s.take(8)
        elif op in (0x140, 0x18C, 0x303):  # glCopyImageSubData, EXT, OES
            args = list(s.get("IIiiiiIIiiiiiii"))
            errors = s.get("Q")
            require(errors <= 1 and (not errors or s.pos + 4 <= len(s.data)),
                    "invalid copy image error count")
            expected = s.get() if errors else 0
            require(not errors or expected in (0x500, 0x501, 0x502), "invalid copy image error")
            # Texture and renderbuffer names can coincide, even within a copy.
            for i in (0, 6):
                name, target = args[i:i + 2]
                if target == 0x8D41:
                    objects = c.rbos
                else:
                    require(target in (0xDE1, 0x806F, 0x8513, 0x8C1A, 0x9009, 0x9100, 0x9102),
                            "invalid copy image target")
                    objects = c.textures
                require(name and name in objects, "unknown copy image object")
                args[i] = objects[name]
                require(min(args[i + 3:i + 6]) >= 0 and args[i + 2] >= (-1 if expected == 0x501 else 0),
                        "invalid copy image offset or level")
            require(min(args[12:]) >= (-1 if expected == 0x501 else 0), "invalid copy image extent")
            if expected:
                self.buffer_probe_error("glCopyImageSubData", "uuiiiiuuiiiiiii", args, expected)
            else:
                c.fn("glCopyImageSubData", "uuiiiiuuiiiiiii")(*args)
        elif op == 0xF7:
            args = list(s.get("7I"))
            require(not args[1] or args[1] in c.textures, "unknown image texture")
            args[1] = c.textures.get(args[1], 0)
            c.fn("glBindImageTexture", "uuibiuu")(*args)
            s.take(8)
        elif op in (
            51,
            31,
            49,
            28,
            50,
            52,
            29,
            33,
            3,
            0x90,
            12,
            0xCF,
            0x311,
            0xEE,
            13,
            0x9F,
            0xA0,
            0xAD,
            0xAE,
            0xA2,
            0xAF,
            0xFB,
            0x101,
            0xFC,
            0xFD,
            0x91,
            70,
            0x108,
            0x10A,
            0x10B,
        ):
            self.buffers(op)
        elif op in (0x17, 0x18, 0x9E):
            self.copy_texture(op)
        elif op == 0x95:  # glBlitFramebuffer
            args = s.get("8i2I")
            errors = s.get("Q")
            if errors:
                mask, filt = args[-2:]
                expected = s.get()
                # Format, sample-count and completeness failures depend on
                # actual FBO state. Execute the call and check the GL error.
                allowed = ((0x501,) if mask & ~0x4500 else
                           (0x500,) if filt not in (0x2600, 0x2601) else (0x502, 0x506))
                require(errors == 1 and expected in allowed, "invalid blit error")
                self.buffer_probe_error("glBlitFramebuffer", "iiiiiiiiuu", args, expected)
            else:
                c.fn("glBlitFramebuffer", "iiiiiiiiuu")(*args)
        elif op == 0xD3:  # glReadBuffer
            src, errors = s.get("IQ")
            if errors:
                expected = 0x500
                if src == 0x405:  # GL_BACK is legal only for the default framebuffer.
                    require(c.binding(0x8CAA), "valid default read buffer")
                    expected = 0x502
                elif 0x8CE0 <= src <= 0x8CFF:
                    require(not c.binding(0x8CAA) or src - 0x8CE0 >= c.binding(0x8CDF),
                            "valid color read buffer")
                    expected = 0x502
                require(src and errors == 1 and s.get() == expected, "invalid read buffer error")
                self.buffer_probe_error("glReadBuffer", "u", (src,), expected)
            else:
                c.fn("glReadBuffer", "u")(src)
        elif op == 0x9D:
            self.copy_buffer()
        elif op == 0xAB:
            self.failed_flush()
        elif op in (0xF6, 0x107, 0x134, 0x135):
            self.pipeline(op)
        elif op in (0x8E, 0x92, 0x93, 0xF8, 0x327):
            self.bind_generated_object(op)
        elif op in (0xBE, 0xBF, 0x213, 0x214, 0xD6, 0xD7, 0xD8, 0xD9, 0x217, 0x218):
            self.sampler_parameter(op)
        elif op in (0x3B, 0xB4, 0xB7, 0xB9, 0x102):
            self.state_scalar(op)
        elif op == 0x41:
            self.program_query()
        elif op == 0x100:
            target, pname, param, errors = s.get("IIiQ")
            # Width, height, layers, samples and fixed sample locations for
            # framebuffers without attachments. Zero extent is legal and
            # deliberately makes an attachmentless framebuffer incomplete.
            require(target in (0x8D40, 0x8CA8, 0x8CA9) and 0x9310 <= pname <= 0x9314
                    and param >= 0 and not errors, "invalid framebuffer default")
            c.fn("glFramebufferParameteri", "uui")(target, pname, param)
        elif op in (0x21B, 0x21C):
            self.texture_buffer(op)
        elif op in (0x103, 0x42, 0x10D, 0x10C):
            # These framebuffer, renderbuffer and texture level queries return one scalar.
            target = s.get()
            args = (target, s.get("i")) if op in (0x10C, 0x10D) else (target,)
            pname, out, errors = s.get("IQQ")
            query, fmt, param = {
                0x103: ("glGetFramebufferParameteriv", "uup", 0x9312),
                0x42: ("glGetRenderbufferParameteriv", "uup", None),
                0x10D: ("glGetTexLevelParameteriv", "uiup", None),
                0x10C: ("glGetTexLevelParameterfv", "uiup", None),
            }[op]
            level_query = op in (0x10C, 0x10D) and texture_level_query(*args, pname)
            rbo_query = op == 0x42 and target == 0x8D41 and pname in RENDERBUFFER_QUERIES
            require((pname == param or level_query or rbo_query) and out and not errors,
                    f"invalid {query} parameters")
            require(s.get("Q") == 1, f"invalid {query} result length")
            expected = s.get("f" if op == 0x10C else "i")
            if rbo_query:
                require(expected >= 0, "negative renderbuffer query result")
            if level_query and pname == 0x8C2D and expected:
                require(expected in c.buffers, "unknown queried texture buffer")
                expected = c.buffers[expected]
            value = F(float("nan")) if op == 0x10C else I(~expected)
            c.fn(query, fmt)(*args, pname, C.byref(value))
            require(value.value == expected, f"{query} result differs from capture")
        elif op == 0x3E:
            target, attachment, pname, out = s.get("IIIQ")
            errors = s.get("Q")
            require(out and errors <= 1, "invalid framebuffer attachment query")
            expected = s.get() if errors else 0
            if not errors:
                recorded = s.blob(4, 4)
                require(len(recorded) == 4, "framebuffer query result size")
            value = I(-1)
            c.fn("glGetFramebufferAttachmentParameteriv", "uuup")(
                target, attachment, pname, C.byref(value)
            )
            require(
                c.fn("glGetError", "", U)() == expected,
                "framebuffer query error differs from capture",
            )
            if not errors and pname == 0x8DA7:  # GL_FRAMEBUFFER_ATTACHMENT_LAYERED
                require(value.value == int.from_bytes(recorded, "little"),
                        "framebuffer layered state differs from capture")
        elif op == 0xC1:
            key, pname, size, length, out, errors = s.get("QIiQQQ")
            require(length and out and errors == 1 and (not key or key in c.syncs),
                    "invalid rejected sync query")
            expected = state_query_error(op, (key, pname, size))
            self.probe_error_query("glGetSynciv", "puipp",
                                   (c.syncs.get(key), pname, size, C.byref(I()), (I * 32)()), expected)
        elif op == 0xBC:
            name, param, out, errors = s.get("IIQQ")
            if errors:
                require(errors == 1 and out and (name in c.queries or name == 0xFFFFFFFF),
                        "invalid rejected query object")
                expected = state_query_error(op, (name, param))
                self.probe_error_query("glGetQueryObjectuiv", "uup",
                                       (c.queries.get(name, name), param, C.byref(U())), expected)
                return
            require(
                name in c.queries and out and not errors, "invalid GLES query result"
            )
            expected = s.blob(4, 4)
            require(len(expected) == 4, "GLES query result length")
            target = c.query_targets.get(name)
            if target in (0x8C88, 0x8C2F):  # Primitives written or any samples passed.
                require(param in (0x8866, 0x8867), "invalid GLES query parameter")
                value = U(~int.from_bytes(expected, "little"))
                c.fn("glGetQueryObjectuiv", "uup")(
                    c.queries[name], param, C.byref(value)
                )
                # Availability depends on scheduling, the final result does not.
                if param == 0x8866:
                    require(
                        bytes(value) == expected,
                        "transform feedback primitive count differs" if target == 0x8C88
                        else "occlusion query result differs",
                    )
        elif op in (0x4D, 0x4E, 0x4F, 0xC6, 0xC7):
            index, pname, out, errors = s.get("IIQQ")
            if errors:
                expected = vertex_query_error(op, index, pname, c.binding(0x8869))
                require(errors == 1 and out and expected, "invalid rejected vertex query")
                fn = {0x4D: "Pointerv", 0x4E: "fv", 0x4F: "iv", 0xC6: "Iiv", 0xC7: "Iuiv"}[op]
                self.probe_error_query("glGetVertexAttrib" + fn, "uup",
                                       (index, pname, C.byref((U * 4)())), expected)
            elif op == 0x4D:
                if out:
                    s.take(8)
            elif op == 0x4F and pname != 0x8626:
                # Unrelated integer VAO metadata retains its original counted layout.
                if out:
                    s.blob(4)
            else:
                require(op in (0x4E, 0x4F) and pname == 0x8626 and out and index < c.binding(0x8869),
                        "invalid current vertex attribute query")
                expected = s.blob(4, 16)
                require(len(expected) == 16, "invalid current vertex attribute size")
                # Poison each lane so a missing write cannot match an expected zero.
                value = (U * 4)(*(~v for v in struct.unpack("<4I", expected)))
                fn = "glGetVertexAttribfv" if op == 0x4E else "glGetVertexAttribiv"
                c.fn(fn, "uup")(index, pname, C.byref(value))
                require(bytes(value) == expected, f"{fn} result differs from capture")
        elif op == 0xB2:
            s.take(12)
            out = s.get("Q")
            s.take(8)
            if out:
                s.blob(4)
        elif op in (0xBA, 0xBD):
            internal = op == 0xBA
            args = s.get("IIIi" if internal else "II")
            out, errors = s.get("QQ")
            if errors:
                require(out and errors == 1, "invalid rejected format or target query")
                expected = state_query_error(op, args)
                fn, fmt = ("glGetInternalformativ", "uuuip") if internal else ("glGetQueryiv", "uup")
                self.probe_error_query(fn, fmt, (*args, (I * 16)()), expected)
            elif out:
                s.blob(4)
        elif op in (0x85, 0x87, 0x89, 0x8B, 0xF1, 0xF3):
            # Integer setters carry a counted vector, floats are inline.
            idx, pointer = s.get("IQ")
            require(pointer, "missing attribute vector")
            if op in (0xF1, 0xF3):
                raw = s.blob(4, 16)
                require(len(raw) == 16, "invalid integer attribute vector size")
                fn = "glVertexAttribI4iv" if op == 0xF1 else "glVertexAttribI4uiv"
            else:
                n = (op - 0x85) // 2 + 1
                raw = s.take(n * 4)
                fn = f"glVertexAttrib{n}fv"
            args = (idx, C.create_string_buffer(raw))
            errors = s.get("Q")
            if errors:
                self.rejected_attrib_value(fn, "up", args, errors)
            else:
                c.fn(fn, "up")(*args)
        elif op == 0x96:
            target, idx, depth, stencil, errors = s.get("IifiQ")
            self.clear_buffer(op, "glClearBufferfi", "uifi", (target, idx, depth, stencil), errors)
        elif op in (0xC8, 0xC9):
            self.invalidate_framebuffer(op)
        elif op in (0x97, 0x98, 0x99):
            target, idx, ptr = s.get("IiQ")
            require(ptr, "missing clear value")
            raw = s.blob(4, 256)
            require(len(raw) == (16 if target == 0x1800 else 4), "clear value count")
            fn = {
                0x97: "glClearBufferfv",
                0x98: "glClearBufferiv",
                0x99: "glClearBufferuiv",
            }[op]
            self.clear_buffer(op, fn, "uip", (target, idx, C.create_string_buffer(raw)), s.get("Q"))
        elif op == 0xA5:
            n, addr = s.get("iQ")
            # A null pointer omits the array length, even for invalid counts.
            buf = s.blob(4, 128) if addr else b""
            errors = s.get("Q")
            if errors:
                require(errors == 1 and n != 0, "recorded glDrawBuffers error")
                expected = s.get()
                if n < 0 or n > c.binding(0x8824):
                    require(expected == 0x501 and (not addr or 4 * n == len(buf)),
                            "invalid draw buffer count error")
                else:
                    require(len(buf) == 4 * n and expected in (0x500, 0x502),
                            "invalid draw buffer target error")
                self.buffer_probe_error("glDrawBuffers", "ip",
                                        (n, C.create_string_buffer(buf) if buf else None), expected)
            else:
                require(4 * n == len(buf), "draw buffer count")
                c.fn("glDrawBuffers", "ip")(n, C.create_string_buffer(buf) if n else None)
        elif op == 0x105:
            program, interface, pname, token, errors = s.get("IIIQQ")
            require(program in c.objects and token and not errors, "invalid program interface query")
            expected = s.blob(4, 4)
            require(len(expected) == 4, "program interface query length")
            value = I(~int.from_bytes(expected, "little"))
            c.fn("glGetProgramInterfaceiv", "uuup")(c.objects[program], interface, pname, C.byref(value))
            require(bytes(value) == expected, "program interface value differs")
        elif op in (0xDE, 0xC4):
            key, n, ptr = s.get("IiQ")
            require(key in c.objects and (ptr or op == 0xDE), "shader name list")
            labels = []
            if ptr:
                require(0 < n <= 256 and s.get("Q") == n, "shader name list")
                for _ in range(n):
                    require(s.get("Q"), "missing varying name")
                    labels.append(s.blob(limit=4096))
            if op == 0xDE:
                mode, errors = s.get("IQ")
                obj = c.objects[key]
                args = (obj, n, (C.c_char_p * n)(*labels) if ptr else None, mode)
                if errors:
                    require(errors == 1, "invalid varying error count")
                    program = c.fn("glIsProgram", "u", B)(obj)
                    if not ptr:
                        # A rejected count carries no string array or length field.
                        require(program and ((n == -1 and mode == 0x8C8C)
                                             or (mode == 0x8C8D and n == c.binding(0x8C8B) + 1)),
                                "invalid varying count probe")
                        expected = 0x501
                    else:
                        require(labels == [b"gl_Position"] and mode == (0 if program else 0x8C8C),
                                "invalid varying mode or object probe")
                        expected = 0x500 if program else 0x502 if c.fn("glIsShader", "u", B)(obj) else 0x501
                    self.probe_error_query("glTransformFeedbackVaryings", "uipu", args, expected)
                    return
                require((ptr or n == 0) and mode in (0x8C8C, 0x8C8D), "invalid varying list or mode")
                c.fn("glTransformFeedbackVaryings", "uipu")(*args)
            else:
                out = s.get("Q")
                s.take(8)
                if out:
                    s.blob(4)
        elif op == 0xC2:
            self.feedback_varying()
        elif op == 0xC3:
            key, ptr = s.get("IQ")
            require(ptr and key in c.objects, "uniform block name")
            name = s.blob(limit=4096)
            s.take(8)
            expected = s.get()
            require(
                c.fn("glGetUniformBlockIndex", "up", U)(c.objects[key], name)
                == expected,
                "uniform block index mismatch",
            )
        elif op == 0xB3:  # glGetActiveUniformsiv
            key, count, indices = s.get("IIQ")
            require(key in c.objects and 0 < count <= 16384 and indices, "uniform index list")
            raw = s.blob(4, 4 * count)
            require(len(raw) == 4 * count, "uniform index count")
            pname, out, errors = s.get("IQQ")
            require(out and not errors, "active uniform query error")
            expected = s.blob(4, 4 * count)
            # PVRCarbon 2026 R2 writes only the first GLint even for multiple
            # indices. GL still needs space for every result, which may differ.
            require(len(expected) in (4, len(raw)), "active uniform result count")
            actual = (I * count)()
            c.fn("glGetActiveUniformsiv", "uipup")(
                c.objects[key], count, (U * count).from_buffer_copy(raw), pname, actual
            )
            require(bytes(actual)[:len(expected)] == expected, "active uniform layout differs from capture")
        elif op == 0xB1:
            s.take(12)
            size, name = s.get("QQ")
            s.take(8)
            if size:
                s.blob(4)
            if name:
                s.blob()
        elif op in (0x40, 0x43, 0x45):
            s.take(8)
            length, text = s.get("QQ")
            s.take(8 + 4 * bool(length))
            if text:
                s.blob()
        elif op == 0x83:
            key = s.get()
            require(key in c.objects, "invalid program")
            c.fn("glValidateProgram", "u")(c.objects[key])
            s.take(8)
        elif op in (0x36, 0x37):
            program, _idx, length, name_len, size, typ, name = s.get("IIIQQQQ")
            require(
                program in c.objects and length <= 4096,
                "unknown uniform program or name size",
            )
            s.take(8 + 4 * (bool(name_len) + bool(size) + bool(typ)))
            if name:
                s.blob(limit=4096)
        elif op in UNIFORM_QUERIES:
            program, loc = s.get("II")
            robust = op >= 0x24A
            size = s.get("i") if robust else 0
            token, errors = s.get("QQ")
            if errors:
                require(token and errors == 1, "invalid uniform query error count")
                self.rejected_uniform_query(op, program, I(loc).value, size)
                return
            require(not robust and program in c.objects and token, "invalid uniform query")
            location = c.uniform_locations.get((program, loc), I(loc).value)
            require(location >= 0, "invalid uniform location")
            expected = s.blob(4, 64)
            if not expected:
                expected = self.uniform_array_element(program, loc, location, op)
            # A GLES uniform query writes at most one mat4. Use a full-sized
            # destination even for a short packet. Opposite initial fills let
            # us verify exactly how many components the driver wrote.
            kind, scalar = {0x4B: ("f", F), 0x4C: ("i", I), 0xC5: ("ui", U)}[op]
            fn = c.fn(f"glGetUniform{kind}v", "uip")
            for fill in (0, 255):
                values = (scalar * 16)()
                C.memset(values, fill, C.sizeof(values))
                fn(c.objects[program], location, values)
                require(
                    bytes(values) == expected.ljust(C.sizeof(values), bytes([fill])),
                    "uniform result differs",
                )
            name = c.uniform_names.get((program, loc), b"")
            if name.endswith(b"[0]"):
                c.array_bindings[program, name] = (location, loc, op, expected)
        elif op in (58, 61, 63):  # Boolean, float or integer query
            pname, out, errors = s.get("IQQ")
            if op == 63 and pname == 0x8E7D:  # GL_MAX_PATCH_VERTICES
                require(out and not errors and s.get("Q") == 1, "invalid patch vertex limit query")
                require(0 < s.get("i") == c.binding(pname), "patch vertex limit differs")
            elif op == 63 and pname in (0x9145, 0x8243):  # Logged message count / next length
                require(out and not errors and s.get("Q") == 1, "invalid debug queue query")
                require(0 <= s.get("i") == c.binding(pname), "debug queue differs")
            elif pname == 0x826D or (pname == 0x8DFA and op == 58):  # debug depth / shader compiler
                name, scalar = {58: ("Boolean", B), 61: ("Float", F), 63: ("Integer", I)}[op]
                require(out and not errors, "invalid scalar state query")
                expected = s.blob(C.sizeof(scalar), C.sizeof(scalar))
                require(len(expected) == C.sizeof(scalar), "invalid scalar state size")
                value = scalar.from_buffer_copy(bytes(b ^ 255 for b in expected))
                c.fn("glGet" + name + "v", "up")(pname, C.byref(value))
                require(bytes(value) == expected,
                        "debug group depth differs" if pname == 0x826D else "shader compiler state differs")
            elif out:
                s.blob(1 if op == 58 else 4)
        elif op == 0xB8:
            query_integer64(s, c)
        elif op in (0x51, 0x53, 0x54, 0x55, 0x56, 0x57, 0xCA, 0xCB, 0xCD, 0x32A):
            kind, objects = {
                0x51: ("Buffer", c.buffers),
                0x53: ("Framebuffer", c.fbos),
                0x54: ("Program", c.objects),
                0x55: ("Renderbuffer", c.rbos),
                0x56: ("Shader", c.objects),
                0x57: ("Texture", c.textures),
                0xCA: ("Query", c.queries),
                0xCB: ("Sampler", c.samplers),
                0xCD: ("TransformFeedback", c.feedback_objects),
                # Use the core entry point for the same VAOs as 0x327–0x329.
                0x32A: ("VertexArray", c.vaos),
            }[op]
            key, errors = s.get("IQ")
            require(not errors, "recorded object query error")
            # A reserved name need not be a live object until first bind.
            # A deleted name may no longer be in the replay namespace.
            s.tag(c.fn("glIs" + kind, "u", B)(objects.get(key, 0)))
        elif op == 68:
            s.take(8)
            a, b = s.get("QQ")
            s.take(8 + 8 * bool(a) + 4 * bool(b))
        elif op in (71, 0xC0):
            s.take(12 if op == 71 else 16)
            if s.get("Q"):
                s.blob()
        elif op in (60, 82):
            s.take(12 if op == 60 else 16)
        elif op in (92, 0x24D):
            layout = s.get("6I")
            x, y, w, h, fmt, typ = layout
            bounded = op == 0x24D  # glReadnPixelsKHR
            if bounded:
                require(s.get() == 4, "unexpected robust read size")
            token = s.get("Q")
            errors = s.get("Q")
            if errors:
                # The driver rejects these debug probes without writing a pixel.
                # The wire packet contains the error and no output array.
                require(errors == 1 and token and not c.bindings.get(0x88EB)
                        and c.pack_read is None and x == y == 0, "recorded GL readback error")
                expected = s.get()
                w, h = I(w).value, I(h).value
                if expected == 0x501:
                    valid = (w, h) in ((-1, 1), (1, -1), (-1, -1)) and (fmt, typ) == (0x1908, 0x1401)
                elif (fmt, typ) == (0x1908, 0x1403):
                    # Only unbounded one-pixel RGBA16 probes. The actual read
                    # below must return the recorded error, not pixel data.
                    valid = (not bounded and w == h == 1 and expected in (0x502, 0x506)
                             and c.fn("glCheckFramebufferStatus", "u", U)(
                                 0x8CA8 if c.es3 else 0x8D40
                             ) == (0x8CD7 if expected == 0x506 else 0x8CD5))
                elif expected == 0x502:
                    valid = (w == h == 1 and (fmt, typ) in {
                        (0x190A, 0x8033), (0x1906, 0x8363), (0x1906, 0x8033), (0x1906, 0x8034),
                        (0x1908, 0x8363), (0x1907, 0x8033), (0x1907, 0x8034),
                        (0x1908, 0x1406), (0x1908, 0x1404), (0x1908, 0x1401),
                    }) or (bounded and (w, h, fmt, typ) == (0x1234, 0x1234, 0x1908, 0x1401))
                else:
                    valid = (expected == 0x506 and (w, h, fmt, typ) == (1, 1, 0x1908, 0x1401)
                             and c.fn("glCheckFramebufferStatus", "u", U)(0x8CA8 if c.es3 else 0x8D40) == 0x8CD7)
                require(valid, "unexpected readback error parameters")
                if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
                    require(s.data[s.pos + 4:s.pos + 16] == struct.pack("<QI", 0, expected),
                            "inconsistent readback error")
                bpp = {0x1403: 8, 0x1404: 16, 0x1406: 16}.get(typ, 4)
                dst = C.create_string_buffer(4 if bounded else pixel_pack(c, 1, 1, bpp).extent)
                c.check()
                if bounded:
                    c.fn("glReadnPixels", "iiiiuuip")(x, y, w, h, fmt, typ, 4, dst)
                else:
                    c.fn("glReadPixels", "iiiiuup")(x, y, w, h, fmt, typ, dst)
                require(c.fn("glGetError", "", U)() == expected, "readback error mismatch")
                c.check()
                return
            require(not bounded, "expected a robust read error")
            if token:
                s.blob()
            if not c.bindings.get(0x88EB) and c.pack_read is not None:
                require(token, "missing PBO control pointer")
            if c.bindings.get(0x88EB):
                require(not token, "pixel pack buffer offset")
                self.pack_pixels(layout)
            elif fmt in (0x1908, 0x80E1) and typ == 0x1401:
                if self.read_format not in (None, fmt):
                    require(self.read_format == 0x1908 and fmt == 0x80E1
                            and self.read_rects == [(0, 0, 1, 1)] and (x, y, w, h) == (0, 0, 1, 1),
                            "mixed RGBA8 and BGRA8 reads")
                    self.read_format = "mixed"
                else:
                    self.read_format = fmt
                require(
                    sum(map(len, self.readbacks)) + w * h * 4 <= 256 << 20,
                    "too many GLES readbacks",
                )
                raw = c.read(x, y, w, h, fmt) if fmt == 0x80E1 else c.read(x, y, w, h)
                self.compare_pack(layout, raw)
                self.readbacks.append(raw)
                self.image_reads.append(raw)
                self.read_rects.append((x, y, w, h))
            elif (fmt, typ) in TYPED_PIXELS:
                unit, kind = TYPED_PIXELS[fmt, typ]
                require(
                    token
                    and 0 < w <= 1024
                    and 0 < h <= 1024
                    and x + w <= 4096
                    and y + h <= 4096
                    and sum(map(len, self.ssbo)) + w * h * unit <= 256 << 20,
                    "unsupported typed readback",
                )
                # Keep all four channels at the requested precision.
                if self.dispatched:
                    c.fn("glMemoryBarrier", "u")(0x400)
                raw = client_pixels(c, layout, unit)
                self.compare_pack(layout, raw)
                self.ssbo.append(raw)
                self.image_reads.append(raw)
                self.read_rects.append((x, y, w, h))
                self.typed_rects.append((x, y, w, h))
                self.typed_formats.add(kind)
                self.mixed = True
            else:
                raise ValueError("unsupported GLES readback extent or pixel format")
        elif op in TEXTURE_PARAMETERS:
            self.texture_parameter(op)
        elif op in TEXTURE_QUERIES:
            self.texture_query(op)
        elif op == 0x13F:
            mask = s.get("I4B")
            require(not s.get("Q"), "recorded glColorMaski error")
            require(mask[0] < c.binding(0x8824), "draw buffer slot out of range")
            c.fn("glColorMaski", "ubbbb")(*mask)
            c.indexed_color_masks[mask[0]] = bytes(map(bool, mask[1:]))
        elif op == 0x156:
            target, index, errors, expected = s.get("IIQI")
            require(not errors, "recorded glIsEnabledi error")
            require(
                c.fn("glIsEnabledi", "uu", B)(target, index) == expected,
                "glIsEnabledi result differs",
            )
        elif op == 0x247:  # glPushDebugGroupKHR
            source, number, length, token = s.get("IIiQ")
            require(source in (0x8249, 0x824A) and token, "invalid debug group")
            label = bytes(s.blob(limit=65536))
            require(not s.get("Q") and (length == len(label) or
                    (length == -1 and b"\0" not in label)), "invalid debug group label")
            c.fn("glPushDebugGroup", "uuip")(source, number, length, C.create_string_buffer(label))
        elif op == 0x246:
            require(not s.get("Q"), "recorded debug group pop error")
            c.fn("glPopDebugGroup", "")()
        elif op == 0x23D:
            callback, user, errors = s.get("QQQ")
            require(not errors, "recorded debug callback error")
            c.fn("glDebugMessageCallback", "pp")(
                replay_debug_message if callback else None, C.byref(DEBUG_USER) if user else None
            )
            c.debug_tokens = callback, user
        elif op == 0x240:  # glGetDebugMessageLogKHR
            count, size = s.get("Ii")
            pointers = s.get("6Q")
            errors, returned = s.get("QI")
            require(not errors and count == returned, "unsupported debug log result")
            query = c.fn("glGetDebugMessageLog", "uipppppp", U)
            if not size and not any(pointers):
                require(count in (0, 1) and query(count, 0, *([None] * 6)) == returned,
                        "unexpected discarded debug messages")
            else:
                require(count == 1 and 0 < size <= 65536 and all(pointers), "invalid debug log layout")
                fields = [s.blob(4, 4) for _ in range(5)]
                message = s.blob(limit=size)
                require(all(len(field) == 4 for field in fields)
                        and 0 < len(message) <= size and message[-1] == 0
                        and struct.unpack("<i", fields[-1])[0] == len(message), "invalid debug log length")
                values = [U() for _ in fields]
                text = C.create_string_buffer(size)
                require(query(1, size, *(C.byref(v) for v in values), text) == 1
                        and [bytes(v) for v in values] == fields
                        and text.raw[:len(message)] == message, "debug log differs")
        elif op == 0x243:  # glGetPointervKHR
            pname, out, errors, expected = s.get("IQQQ")
            require(pname in (0x8244, 0x8245) and out and not errors, "invalid debug pointer query")
            slot = pname - 0x8244
            require(c.debug_tokens[slot] == expected, "debug pointer token differs")
            local = C.addressof(DEBUG_USER) if slot else C.cast(replay_debug_message, P).value
            actual = P(1)
            c.fn("glGetPointerv", "up")(pname, C.byref(actual))
            require(actual.value == (local if expected else None), "debug pointer differs")
        elif op == 0x23E:
            source, kind, severity = s.get("3I")
            require(s.get("IQ") == (0, 0), "debug message IDs")
            enabled, errors = s.get("IQ")
            require(not errors and enabled in (0, 1), "invalid debug message filter")
            # dEQP filters out non-error diagnostics such as the Mesa warning
            # emitted by glCheckFramebufferStatus on an incomplete framebuffer.
            c.fn("glDebugMessageControl", "uuuipb")(source, kind, severity, 0, None, enabled)
        elif op in (0xF9, 0x136, 0x137, 0x138, 0x139):
            self.vertex_binding(op)
        elif op in (140, 0xF4):
            # Integer input attributes preserve their values, unlike the float
            # conversion performed by glVertexAttribPointer(normalized=False).
            if op == 0xF4:
                index, size, kind, stride, _token = s.get("IiIiQ")
                normalized = None
            else:
                index, size, kind, normalized, stride, _token = s.get("IiIIiQ")
            errors = s.get("Q")
            buffer = c.bindings.get(0x8892, 0)
            if errors:
                require(errors == 1 and not buffer and not c.binding(0x8894),
                        "invalid attribute pointer probe")
                expected = attrib_format_result(op, index, size, kind, normalized or 0, stride,
                                                bool(_token), c.vao, c.binding(0x8869), c.binding(0x82D9))
                require(expected, "valid attribute pointer reported an error")
                # Only nullness is relevant. Never pass a trace address to GLES.
                data = C.byref(U()) if _token else None
                if normalized is None:
                    self.probe_error_query("glVertexAttribIPointer", "uiuip",
                                           (index, size, kind, stride, data), expected)
                else:
                    self.probe_error_query("glVertexAttribPointer", "uiubip",
                                           (index, size, kind, normalized, stride, data), expected)
                return
            if op == 0xF4:
                require(0x1400 <= kind <= 0x1405, "invalid integer attribute type")
            else:
                attribute_bytes(size, kind)  # Validate before binding a VBO pointer.
            require(
                index < 32 and 1 <= size <= 4 and 0 <= stride <= 4096,
                "unsupported vertex attribute",
            )
            c.arrays[index] = (size, kind, normalized, stride, buffer, _token)
            if buffer:
                require(_token < 16 << 20, "invalid attribute buffer offset")
                if normalized is None:
                    c.fn("glVertexAttribIPointer", "uiuip")(
                        index, size, kind, stride, _token
                    )
                else:
                    c.fn("glVertexAttribPointer", "uiubip")(
                        index, size, kind, normalized, stride, _token
                    )
            elif (op == 0x8C and kind in (0x8D9F, 0x8368) and not c.vao and
                  (index, normalized, stride, _token) == (0, 1, 0, 0) and
                  s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C)):
                # Positive four-component controls alongside the rejected packed types.
                require(s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0),
                        "inconsistent packed attribute query")
                self.buffer_probe_error("glVertexAttribPointer", "uiubip",
                                        (index, size, kind, normalized, stride, None), 0)
        elif op == 130:
            program = s.get()
            require(not program or program in c.objects, "unknown GL program")
            c.bound_program = program
            c.fn("glUseProgram", "u")(c.objects[program] if program else 0)
            s.take(8)
        elif op in (4, 5, 6):
            target, obj = s.get("II")
            objects = {4: c.fbos, 5: c.rbos, 6: c.textures}[op]
            # GLES allows a previously unused name to be created on bind.
            # Allocate in the replay namespace just as for an explicit glGen*.
            errors = s.get("Q")
            if errors:
                if op == 6:
                    expected = s.get()
                    invalid_target = target in (0, 0x8D40) and expected == 0x500
                    mismatch = target in (0xDE1, 0x8513, 0x806F, 0x8C1A, 0x9009) and expected == 0x502
                    require(errors == 1 and objects.get(obj) and (invalid_target or mismatch),
                            "invalid glBindTexture error")
                    self.buffer_probe_error("glBindTexture", "uu", (target, objects[obj]), expected)
                    return
                invalid = {4: (0xFFFFFFFF, 0x8D41), 5: (0xFFFFFFFF, 0x8D40)}
                require(not obj and target in invalid.get(op, ()) and errors == 1
                        and s.get() == 0x500, "recorded GL object binding error")
                name = "glBindFramebuffer" if op == 4 else "glBindRenderbuffer"
                self.buffer_probe_error(name, "uu", (target, 0), 0x500)
                return
            if obj and obj not in objects:
                kind = {4: "Framebuffers", 5: "Renderbuffers", 6: "Textures"}[op]
                live = U()
                c.fn("glGen" + kind, "ip")(1, C.byref(live))
                require(live.value, "implicit GL object allocation failed")
                objects[obj] = live.value
            c.fn(
                {4: "glBindFramebuffer", 5: "glBindRenderbuffer", 6: "glBindTexture"}[
                    op
                ],
                "uu",
            )(target, objects.get(obj, 0))
        else:
            self.shader(op)
        c.check()

    def texture_buffer(self, op):
        s, c = self.s, self.ctx
        target, internal, key = s.get("III")
        region = s.get("qq") if op == 0x21C else ()
        require(not s.get("Q") and target == 0x8C2A and internal in TEXTURE_BUFFER_FORMATS,
                "invalid texture buffer parameters")
        require(key and key in c.buffers and c.buffer_sizes.get(key)
                and c.binding(0x8C2C) in c.textures.values(),
                "missing texture buffer or texture")
        if region:
            offset, size = region
            alignment = c.binding(0x919F)
            require(alignment and offset >= 0 and offset % alignment == 0 and size > 0
                    and offset + size <= c.buffer_sizes[key], "invalid texture buffer range")
            c.fn("glTexBufferRange", "uuuqq")(target, internal, c.buffers[key], offset, size)
        else:
            c.fn("glTexBuffer", "uuu")(target, internal, c.buffers[key])

    def texture_buffer_map(self, offset, length, access, token, initial):
        """Only a read-only texture buffer map produces a compute readback."""
        s, c = self.s, self.ctx
        target = 0x8C2A
        key = c.bindings.get(target)
        require(key and token and key in c.buffers and c.binding(target) == c.buffers[key]
                and offset + length <= c.buffer_sizes.get(key, 0),
                "invalid texture buffer mapping")
        if access == 1:
            # PVR may embed the mapped bytes. Only the replay driver can
            # supply the result of the preceding image stores.
            require(len(initial) in (0, length), "invalid texture buffer read extent")
            require(sum(map(len, self.ssbo)) + length <= 256 << 20,
                    "storage output exceeds limit")
            c.fn("glMemoryBarrier", "u")(0x200)  # GL_BUFFER_UPDATE_BARRIER_BIT
            actual = self.replay_map_pair(target, offset, length, access, check_unmap=False)
            self.ssbo.append(actual)
            self.mixed = True
            return
        require((access == 3 or (access & 2 and not access & ~0x2E))
                and (not initial or (access == 3 and len(initial) == length)),
                "invalid texture buffer mapping")
        # The CTS checks for errors between mapping and unmapping. No GL
        # command that might change the source binding may intervene.
        if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
            require(s.get("IQI") == (0x0200003C, 0, 0), "texture buffer map error")
        require(s.get() in (0x02000311, 0x020000EE) and s.get() == target, "texture buffer unmap")
        upload = s.blob(limit=length)
        require(len(upload) == length and s.get("QI") == (0, 1), "invalid texture buffer upload")
        ptr = c.fn("glMapBufferRange", "uqqu", P)(target, offset, length, access)
        require(ptr, "texture buffer map failed")
        try:
            if initial:
                require(C.string_at(ptr, length) == initial, "texture buffer mapped input differs")
            C.memmove(ptr, bytes(upload), length)
        finally:
            require(c.fn("glUnmapBuffer", "u", B)(target), "texture buffer unmap failed")
        self.patch_buffer(target, offset, upload)

    def texture_query(self, op):
        s, c = self.s, self.ctx
        query, scalar = TEXTURE_QUERIES[op]
        target, pname, out, errors, count = s.get("IIQQQ")
        border = pname == 0x1004  # TEXTURE_BORDER_COLOR always returns RGBA.
        require(out and not errors and count == (4 if border else 1), "invalid texture query output")
        if target in (0x9100, 0x9102):  # Multisample textures have no sampler state.
            require(pname in MULTISAMPLE_TEXTURE_QUERIES,
                    "invalid multisample texture query")
        else:
            require(target in (0x0DE1, 0x8513, 0x806F, 0x8C1A, 0x9009), "invalid texture query target")
        result = scalar * 4 if border else scalar
        expected = s.take(C.sizeof(result))
        if not border:
            require(valid_texture_state(target, pname, scalar.from_buffer_copy(expected).value),
                    "invalid texture parameter query")
        # Check all bytes, including zero channels the driver might leave unwritten.
        actual = result.from_buffer_copy(bytes(b ^ 0xFF for b in expected))
        c.fn(query, "uup")(target, pname, C.byref(actual))
        require(bytes(actual) == expected, f"{query} result differs from capture")

    def texture_parameter(self, op):
        s, c = self.s, self.ctx
        name, kind = TEXTURE_PARAMETERS[op]
        target, pname = s.get("II")
        if op in (106, 108):
            value = arg = s.get(kind)
            fmt = "uu" + kind
        else:
            require(s.get("Q"), "missing texture parameter pointer")
            data = s.blob(4, 16)
            require(len(data) == (16 if pname == 0x1004 else 4),
                    "invalid texture parameter length")
            value = struct.unpack_from("<" + kind, data)[0]
            arg = C.create_string_buffer(data, 16)
            fmt = "uup"
        errors = s.get("Q")
        if errors:
            expected = texture_parameter_error(op, target, pname, value)
            require(errors == 1 and expected and s.get() == expected,
                    f"invalid {name} error")
            self.buffer_probe_error(name, fmt, (target, pname, arg), expected)
        else:
            c.fn(name, fmt)(target, pname, arg)

    def rejected_uniform_query(self, op, program, location, size):
        c = self.ctx
        expected = uniform_query_error(op, program, location, size, c.bound_program, c.uniform_names)
        if program == 0xFFFFFFFF:
            require(program not in c.objects and program not in c.objects.values(), "uniform name in use")
            local = program
        else:
            require(program in c.objects, "unknown uniform query object")
            local = c.objects[program]
        if location >= 0:
            location = c.uniform_locations[c.bound_program, location]
            require(location >= 0, "inactive uniform query location")
        fn = "glGet" + UNIFORM_QUERIES[op][0]
        # Use local scratch storage even on the failure path. Never dereference
        # the recorded pointer or consume an output array on an error.
        data = C.create_string_buffer(max(64, size))
        if op >= 0x24A:
            self.probe_error_query(fn, "uiip", (local, location, size, data), expected)
        else:
            self.probe_error_query(fn, "uip", (local, location, data), expected)

    def rejected_attrib_value(self, name, fmt, args, errors):
        require(errors == 1 and self.s.pos + 20 <= len(self.s.data) and
                0 < self.ctx.binding(0x8869) <= args[0], "invalid vertex attribute rejection")
        self.probe_error_query(name, fmt, args, 0x501)

    def check_probe_error(self, name, expected):
        s = self.s
        require(s.get() == expected and
                s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, expected),
                f"inconsistent {name} probe error")

    def probe_error_query(self, name, fmt, args, expected):
        self.check_probe_error(name, expected)
        self.buffer_probe_error(name, fmt, args, expected)

    def sampler_parameter(self, op):
        s, c = self.s, self.ctx
        query = op in (0xBE, 0xBF, 0x213, 0x214)
        if op in (0xBE, 0xBF) and s.data[s.pos + 16:s.pos + 24] == bytes(8):
            self.state_scalar(op)
            return
        suffix = {0xBE: "fv", 0xBF: "iv", 0x213: "Iiv", 0x214: "Iuiv", 0xD6: "f",
                  0xD7: "fv", 0xD8: "i", 0xD9: "iv", 0x217: "Iiv", 0x218: "Iuiv"}[op]
        name = ("glGetSamplerParameter" if query else "glSamplerParameter") + suffix
        key, param = s.get("II")
        known = key in c.samplers
        if query:
            require(s.get("Q"), "missing sampler output pointer")
            fmt, arg = "uup", (U * 4)()
            invalid = (0x1234, 0x1004) if op in (0x213, 0x214) else (0xFFFFFFFF, 0x2800)
            require(param == 0xFFFFFFFF if known else (key, param) == invalid, "unexpected sampler query")
        else:
            if suffix.endswith("v"):
                require(s.get("Q"), "missing sampler input pointer")
                data = s.blob(4, 16)
                require(len(data) == (16 if param == 0x1004 else 4) and not any(data[4:]),
                        "invalid sampler parameter vector")
                value = struct.unpack_from("<I", data)[0]
                fmt, arg = "uup", C.create_string_buffer(data, 16)
            else:
                value = s.get()
                fmt = "uu" + suffix
                arg = struct.unpack("<" + suffix, struct.pack("<I", value))[0]
            if op in (0xD6, 0xD8) and s.data[s.pos:s.pos + 8] == bytes(8):
                require(known, "unknown sampler")
                s.take(8)
                c.fn(name, fmt)(c.samplers[key], param, arg)
                return
            # Restrict failed calls to the actual enum and value pairs the probes exercise.
            bad_enum = 0xBF800000 if suffix.startswith("f") else 0xFFFFFFFF
            if known:
                valid = ((param == 0x8A48 and value == (0x1100 if op == 0x218 else bad_enum))
                         or (param == 0x2802 and op <= 0xD9 and value == bad_enum)
                         or (param == 0x1004 and op == 0xD8 and value == 0)
                         or (param == 0xFFFFFFFF and op in (0x217, 0x218) and value == 0))
            else:
                pair = {0xD6: (0x813A, 0xC47A0000), 0xD7: (0x2802, 0xC47A0000),
                        0xD8: (0x2802, 0x812F), 0xD9: (0x2802, 0x812F)}.get(op, (0x1004, 0))
                valid = key == 0xFFFFFFFF and (param, value) == pair
            require(valid, "unexpected sampler parameter probe")
        require(s.get("Q") == 1, "invalid sampler error count")
        if known:
            obj = c.samplers[key]
        else:
            obj = 0xFFFFFFFE
            require(obj not in c.samplers.values() and not c.fn("glIsSampler", "u", B)(obj),
                    "sampler probe name already in use")
        self.probe_error_query(name, fmt, (obj, param, arg), 0x500 if known else 0x502)

    def bind_generated_object(self, op):
        """Replay bindings for which a nonzero name must first be generated."""
        s, c = self.s, self.ctx
        kind, namespace, negative_args = {
            0x8E: ("Query", "queries", [0x8C2F]),
            0x92: ("Sampler", "samplers", [0]),
            0x93: ("TransformFeedback", "feedback_objects", [0x8E22]),
            0xF8: ("ProgramPipeline", "pipelines", []),
            0x327: ("VertexArray", "vaos", []),
        }[op]
        objects = getattr(c, namespace)
        fn = "glBeginQuery" if op == 0x8E else "glBind" + kind
        args = [] if op in (0xF8, 0x327) else [s.get()]
        fmt = "u" * (len(args) + 1)
        key, errors = s.get("IQ")
        if errors:
            # The lifetime.bind_no_gen cases deliberately exercise an unused
            # name. Require both the recorded failure and a real driver error.
            require(errors == 1, f"unexpected recorded {fn} error count")
            if op == 0x8E and (key in objects or not key):
                target = args[0]
                if target == 0xFFFFFFFF and key in objects:
                    expected = 0x500
                else:
                    # An established occlusion query cannot change target.
                    invalid = (target == 0x8C88 and c.query_targets.get(key) == 0x8C2F) or (
                        not key and target == 0x8C2F and 0x8C2F in c.query_targets.values())
                    if key and key not in c.query_targets and target in (0x8C2F, 0x8D6A, 0x8C88):
                        # Both occlusion modes share one active query slot.
                        active = U()
                        slot = 0x8C2F if target == 0x8D6A else target
                        c.fn("glGetQueryiv", "uup")(slot, 0x8865, C.byref(active))
                        invalid = active.value in objects.values() and active.value != objects[key]
                    require(invalid, "unexpected recorded glBeginQuery error")
                    expected = 0x502
                self.probe_error_query(fn, fmt, (target, objects.get(key, 0)), expected)
                return
            if op == 0x92 and key in objects and args == [c.binding(0x8B4D)]:
                self.probe_error_query(fn, fmt, (args[0], objects[key]), 0x501)
                return
            if op == 0x93 and key in objects:
                bound = c.binding(0x8E25)
                if args == [0xFFFFFFFF]:
                    code = 0x500
                else:
                    require(args == [0x8E22] and c.binding(0x8E24) and not c.binding(0x8E23)
                            and objects[key] != bound, "unexpected transform feedback bind error")
                    code = 0x502
                self.probe_error_query(fn, fmt, (args[0], objects[key]), code)
                require(c.binding(0x8E25) == bound, "failed transform feedback bind changed binding")
                return
            if op == 0x92 and args == [1] and key not in objects:
                require(s.data[s.pos + 4:s.pos + 20] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                        "inconsistent sampler bind error")
                negative_args = [1]
            expected = s.get()
            require(
                expected == 0x0502 and args == negative_args and key and key not in objects,
                f"unexpected recorded {fn} error",
            )
            # Some traces also store the application's glGetError result.
            # Check it without consuming the following command.
            if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
                require(
                    s.data[s.pos + 4:s.pos + 16] == struct.pack("<QI", 0, expected),
                    f"inconsistent recorded {fn} error",
                )
            # glIs* can be false for names reserved by glGen* but not bound.
            # Mesa prints the rejected name in its debug log. For the feedback
            # probes use the deleted local name or the explicit UINT_MAX sentinel.
            reserved = set(objects.values())
            removed = getattr(c, "deleted_feedback", {}) if op == 0x93 else {}
            if op == 0x93 and (key in removed or key == 0xFFFFFFFF):
                live = removed.get(key, 0xFFFFFFFF)
                require(live not in reserved, "feedback probe name reused")
            else:
                live = 0xFFFFFFFF
                while live in reserved or live == key:
                    live -= 1
            require(live > 0, "no unused object name")
            is_object = c.fn("glIs" + kind, "u", B)
            require(not is_object(live), "object name already in use")
            c.check()
            c.fn(fn, fmt)(*args, live)
            require(c.fn("glGetError", "", U)() == expected, f"{fn} error mismatch")
            require(not is_object(live), f"{fn} unexpectedly created an object")
            return

        require(key in objects if key else op != 0x8E, f"unknown {kind} object")
        if op == 0x93:
            require(args[0] == 0x8E22, "invalid transform feedback binding")
        c.fn(fn, fmt)(*args, objects.get(key, 0))
        if op == 0xF8:
            c.bound_pipeline = key
        elif op == 0x327:
            c.bind_array(key)
        elif op == 0x8E:
            c.query_targets[key] = args[0]

    def pipeline(self, op):
        s, c = self.s, self.ctx
        key = s.get()
        require(key in c.pipelines, "unknown program pipeline")
        pipeline = c.pipelines[key]
        if op == 0x135:
            require(not s.get("Q"), "recorded pipeline validation error")
            c.fn("glValidateProgramPipeline", "u")(pipeline)
        elif op == 0x107:
            pname, ptr, errors = s.get("IQQ")
            require(ptr and not errors and s.get("Q") == 1, "invalid pipeline query")
            expected = s.get()
            if pname in (0x8259, 0x8B31, 0x8B30, 0x91B9, 0x8DD9, 0x8E88, 0x8E87):
                require(not expected or expected in c.objects, "unknown pipeline program")
                expected = c.objects.get(expected, 0)
            else:
                require(pname in (0x8B83, 0x8B84), "unsupported pipeline query")
            value = I(~expected)
            c.fn("glGetProgramPipelineiv", "uup")(pipeline, pname, C.byref(value))
            require(U(value.value).value == expected, "pipeline query result differs from capture")
        else:
            stages = s.get() if op == 0x134 else None
            program, errors = s.get("IQ")
            require(not errors and (not program or program in c.objects), "invalid pipeline program")
            live = c.objects.get(program, 0)
            if stages is None:
                c.fn("glActiveShaderProgram", "uu")(pipeline, live)
                c.active_programs[key] = program
            else:
                c.fn("glUseProgramStages", "uuu")(pipeline, stages, live)

    def vertex_binding(self, op):
        """Replay ES 3.1 vertex format and source binding as separate calls."""
        s, c = self.s, self.ctx
        name, fmt, wire = {
            0xF9: ("glBindVertexBuffer", "uuqi", "IIqi"),
            0x136: ("glVertexAttribBinding", "uu", "II"),
            0x137: ("glVertexAttribFormat", "uiubu", "IiIII"),
            0x138: ("glVertexAttribIFormat", "uiuu", "IiII"),
            0x139: ("glVertexBindingDivisor", "uu", "II"),
        }[op]
        args = list(s.get(wire))
        errors = s.get("Q")
        require(errors <= 1, "invalid vertex binding error count")
        if errors and op in (0x137, 0x138):
            expected = attrib_format_result(op, *args[:3], args[3] if op == 0x137 else 0, args[-1],
                                            False, c.vao, c.binding(0x8869), c.binding(0x82D9))
            self.probe_error_query(name, fmt, args, expected)
            return
        expected = s.get() if errors else 0
        if errors:
            require(expected in (0x501, 0x502), "unexpected recorded vertex binding error")
            if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
                require(s.data[s.pos + 4:s.pos + 16] == struct.pack("<QI", 0, expected),
                        "inconsistent vertex binding error")
        if op == 0xF9:
            key = args[1]
            if key and key not in c.buffers:
                # glBindVertexBuffer must not create an ungenerated name.
                require(expected == 0x502 and c.vao, "unknown vertex buffer")
                live = 0xFFFFFFFF
                reserved = set(c.buffers.values())
                while live in reserved or live == key:
                    live -= 1
                require(live and not c.fn("glIsBuffer", "u", B)(live), "buffer already in use")
                args[1] = live
            else:
                args[1] = c.buffers.get(key, 0)
        if op == 0x137:
            require(args[3] in (0, 1), "invalid vertex normalization")
        c.fn(name, fmt)(*args)
        require(c.fn("glGetError", "", U)() == expected, f"{name} error mismatch")
        if not errors:
            c.split_vaos.add(c.vao)

    def bound_vertex_span(self, index):
        # glVertexAttribPointer and glVertexAttribDivisor can reset a split
        # binding. Read the effective VAO layout, including zero byte strides.
        c = self.ctx

        def attribute(pname):
            value = I()
            c.fn("glGetVertexAttribiv", "uup")(index, pname, C.byref(value))
            return value.value

        slot = attribute(0x82D4)
        relative = attribute(0x82D5)
        components, typ = attribute(0x8623), attribute(0x8625)
        live = U(attribute(0x889F)).value
        key = next((k for k, v in c.buffers.items() if v == live), None)
        require(live and key and 1 <= components <= 4, "missing vertex buffer binding")
        offset, stride, divisor = C.c_int64(), I(), I()
        c.fn("glGetInteger64i_v", "uup")(0x82D7, slot, C.byref(offset))
        get = c.fn("glGetIntegeri_v", "uup")
        get(0x82D8, slot, C.byref(stride))
        get(0x82D6, slot, C.byref(divisor))
        c.check()
        require(min(relative, offset.value, stride.value) >= 0, "invalid vertex binding range")
        return key, offset.value + relative, stride.value, U(divisor.value).value, attribute_bytes(components, typ)

    def state_scalar(self, op):
        """Replay observed scalar queries. Select output width from the API, never the archive."""
        s, c = self.s, self.ctx
        first, second, ptr, errors = s.get("IIQQ")
        require(ptr and not errors, "invalid state query")
        name, value_type = {
            0x3B: ("glGetBufferParameteriv", I),
            0xB4: ("glGetBufferParameteri64v", C.c_int64),
            0xB7: ("glGetInteger64i_v", C.c_int64),
            0xB9: ("glGetIntegeri_v", I),
            0x102: ("glGetBooleani_v", B),
            0xBE: ("glGetSamplerParameterfv", F),
            0xBF: ("glGetSamplerParameteriv", I),
        }[op]
        width = C.sizeof(value_type)
        expected = s.blob(width, width)
        require(len(expected) == width, "state query result length")
        if op in (0xBE, 0xBF):
            require(first in c.samplers, "unknown sampler for state query")
            # Wrap S/T/R, mag/min filter, min/max LOD, compare mode/function.
            require(
                second
                in (
                    0x2802,
                    0x2803,
                    0x8072,
                    0x2800,
                    0x2801,
                    0x813A,
                    0x813B,
                    0x884C,
                    0x884D,
                ),
                "unsupported sampler parameter",
            )
            first = c.samplers[first]
        elif op in (0x3B, 0xB4):
            require(
                first
                in (0x8892, 0x8893, 0x88EB, 0x88EC, 0x8F36, 0x8F37, 0x8C8E, 0x8A11)
                and (
                    second in (0x8764, 0x8765)
                    or (
                        first in (0x8892, 0x8F36, 0x8C8E, 0x8A11)
                        and second in (0x88BC, 0x911F, 0x9120, 0x9121)
                    )
                )
                and c.bindings.get(first),
                "unsupported buffer parameter or missing binding",
            )
        elif first in (0x91BE, 0x91BF):  # compute work group count / size
            require(second < 3, "compute work group axis out of range")
        elif first in INDEXED_LIMITS:
            require(second < c.binding(INDEXED_LIMITS[first]), "indexed state slot out of range")
            if op != 0x102 and first in (0x92C1, 0x90D3, 0x8F3A):
                objects = c.textures if first == 0x8F3A else c.buffers
                key = int.from_bytes(expected, "little")
                require(not key or key in objects, "unknown indexed object name")
                expected = objects.get(key, 0).to_bytes(width, "little")
        elif first in (0x8009, 0x883D, 0x80C8, 0x80C9, 0x80CA, 0x80CB, 0x0C23):
            require(second < c.binding(0x8824), "draw buffer slot out of range")
            if first == 0x0C23:  # GL_COLOR_WRITEMASK
                # Carbon stores only red. Reconstruct all four components from
                # the GL defaults and the most recent global or indexed setter.
                mask = c.indexed_color_masks.get(second, c.color_mask)
                require(int.from_bytes(expected, "little") == mask[0], "recorded color mask differs")
                expected = bytes((value_type * 4)(*mask))
                value_type = value_type * 4
        else:
            require(op != 0x102, "unsupported indexed boolean query")
            if op == 0xB9:
                require(first in (0x8C8F, 0x8A28), "unsupported indexed buffer binding")
                # Captures use application names. Mesa can allocate different IDs.
                key = int.from_bytes(expected, "little")
                if first == 0x8C8F and key:
                    # Deleting a buffer does not release references held by
                    # other, currently unbound transform feedback objects.
                    slot = (c.binding(0x8E25), second)
                    pair = c.feedback_slots.get(slot)
                    require(
                        pair and pair[0] == key,
                        "unknown transform feedback buffer name",
                    )
                    expected = bytes(U(pair[1]))
                else:
                    require(not key or key in c.buffers, "unknown indexed buffer name")
                    expected = bytes(U(c.buffers.get(key, 0)))
            else:
                require(
                    first in (0x8C84, 0x8C85, 0x8A29, 0x8A2A),
                    "unsupported indexed buffer range",
                )
            limit = 0x8C8B if first in (0x8C8F, 0x8C84, 0x8C85) else 0x8A2F
            require(second < c.binding(limit), "indexed buffer slot out of range")
        value = value_type.from_buffer_copy(bytes(b ^ 0xFF for b in expected))
        c.fn(name, "uup")(first, second, C.byref(value))
        require(bytes(value) == expected, f"{name} result differs from capture")

    def mapped_queries(self, target, offset, length, access, errors, token, captured):
        """Replay contiguous buffer-state queries while the real GL mapping is live."""
        s, c = self.s, self.ctx
        if target not in (0x8892, 0x8F36, 0x8C8E, 0x8A11):
            return False
        pos = s.pos
        while s.data[pos : pos + 4] == b"\x3c\x00\x00\x02":
            pos += 16
        if s.data[pos : pos + 4] not in (b"\x3b\x00\x00\x02", b"\xb4\x00\x00\x02"):
            return False
        key = c.bindings.get(target)
        require(
            key
            and token
            and not errors
            and offset + length <= c.buffer_sizes.get(key, 0)
            and not (access & ~0x3F)
            and len(captured) in ((0, length) if access == 1 else (0,)),
            "invalid queried mapping",
        )
        ptr = c.fn("glMapBufferRange", "uqqu", P)(target, offset, length, access)
        require(ptr, "queried mapping failed")
        try:
            if access == 1:
                data = C.string_at(ptr, length)
                require(not captured or captured == data, "queried buffer contents differ")
                if os.getenv("MTK_GLES_STATE_MAPS") == "1":
                    require(offset == 0 and length == 16 and len(self.ssbo) < 4,
                            "unexpected buffer state readback")
                    self.ssbo.append(data)
                if target == 0x8C8E:
                    self.feedback_bytes += length
                    require(self.feedback_bytes <= 256 << 20, "transform feedback output too large")
                    if path := os.getenv("MTK_GLES_TF"):
                        with Path(path).open("ab") as trace:
                            trace.write(struct.pack("<QQ", offset, length) + data)
            while True:
                op = s.get()
                if op == 0x0200003C:
                    require(s.get("QI") == (0, 0), "recorded error in queried mapping")
                    c.check()
                elif op in (0x0200003B, 0x020000B4):
                    require(s.get() == target, "mapped parameter target mismatch")
                    s.pos -= 4
                    self.state_scalar(op & 0xFFFF)
                    c.check()
                else:
                    require(op in (0x02000311, 0x020000EE), "missing queried unmap")
                    break
            s.tag(target)
            upload = s.blob()
            require(not s.get("Q"), "recorded queried unmap error")
            s.tag(1)
            # A write map with explicit flush and no flush calls commits no bytes.
            writable = (access & 2) and not (access & 0x10)
            require(
                len(upload) == (length if writable else 0), "queried map upload length"
            )
            if writable:
                C.memmove(ptr, upload, length)
                self.patch_buffer(target, offset, upload)
        finally:
            require(c.fn("glUnmapBuffer", "u", B)(target), "queried unmap failed")
        return True

    def sync(self, op):
        """Map wire tokens to live GLsync objects in this context only."""
        s, c = self.s, self.ctx
        if op == 0xAA:
            condition, flags, errors = s.get("IIQ")
            if errors:
                expected = sync_probe_error(op, condition, flags, 0)
                require(errors == 1 and s.get("IQ") == (expected, 0), "invalid failed fence")
                self.sync_error_query(expected)
                self.buffer_probe_error("glFenceSync", "uu", (condition, flags), expected, P)
                return
            key = s.get("Q")
            require(
                condition == 0x9117 and not flags and not errors,
                "invalid fence command",
            )
            require(key and key not in c.syncs, "null or duplicate fence token")
            live = c.fn("glFenceSync", "uu", P)(condition, flags)
            require(live, "fence creation failed")
            c.syncs[key] = live
            return
        key = s.get("Q")
        if op == 0xA1:
            errors = s.get("Q")
            if errors:
                require(errors == 1 and key == 1 and not c.syncs and s.get() == 0x501,
                        "invalid rejected fence deletion")
                self.sync_error_query(0x501)
                # Never pass the recorded sentinel as a pointer. Retire a local
                # fence, then verify the name is invalid before repeating deletion.
                local = c.fn("glFenceSync", "uu", P)(0x9117, 0)
                require(local, "probe fence creation failed")
                c.fn("glDeleteSync", "p")(local)
                require(not c.fn("glIsSync", "p", B)(local), "probe fence still live")
                self.buffer_probe_error("glDeleteSync", "p", (local,), 0x501)
                return
            if not key:
                c.fn("glDeleteSync", "p")(None)
                return
            require(key in c.syncs, "unknown or deleted fence")
            live = c.syncs[key]
            c.fn("glDeleteSync", "p")(live)
            # The recorder can reuse an address as soon as it has been deleted.
            del c.syncs[key]
            return
        require(not key or key in c.syncs, "unknown or deleted fence")
        live = c.syncs.get(key)
        flags, timeout, errors = s.get("IQQ")
        if errors:
            expected = sync_probe_error(op, key, flags, timeout)
            require(errors == 1 and s.get() == expected, "invalid fence wait error")
            args = (live, flags, timeout)
            if op == 0xF5:
                self.sync_error_query(expected)
                self.buffer_probe_error("glWaitSync", "puQ", args, expected)
            else:
                require(s.get() == 0x911D, "missing GL_WAIT_FAILED")
                self.sync_error_query(expected)
                c.check()
                failed = c.fn("glClientWaitSync", "puQ", U)(*args)
                require(c.fn("glGetError", "", U)() == expected and failed == 0x911D,
                        "client wait rejection mismatch")
            return
        require(live, "unknown or deleted fence")
        if op == 0xF5:
            require(not flags and timeout == (1 << 64) - 1, "invalid server wait")
            c.fn("glWaitSync", "puQ")(live, flags, timeout)
            return
        # Client wait completion is timing-dependent. Validate both results
        # independently and reject GL_WAIT_FAILED, including on recorded calls.
        outcomes = (0x911A, 0x911B, 0x911C)
        recorded = s.get()
        require(flags in (0, 1) and recorded in outcomes, "invalid client wait")
        actual = c.fn("glClientWaitSync", "puQ", U)(live, flags, timeout)
        require(actual in outcomes, "client wait failed")

    def sync_error_query(self, expected):
        s = self.s
        require(s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, expected),
                "inconsistent sync error query")

    def rejected_feedback(self, op, name, fmt, args):
        c = self.ctx

        def state():
            return c.binding(0x8E24), c.binding(0x8E23), c.binding(0x8E25)

        active, paused, bound = state()
        code = 0x502
        if op == 0x8F:  # glBeginTransformFeedback
            if args == [0xFFFFFFFF]:
                code = 0x500
            elif active:
                require(args == [0], "unexpected active feedback begin mode")
            else:
                require(args == [4], "unexpected rejected feedback mode")
                program = c.binding(0x8B8D)
                if program:
                    varyings, buffer = I(-1), I(-1)
                    c.fn("glGetProgramiv", "uup")(program, 0x8C83, C.byref(varyings))
                    c.fn("glGetIntegeri_v", "uup")(0x8C8F, 0, C.byref(buffer))
                    require(not varyings.value or not buffer.value, "valid feedback begin state")
        elif op == 0xD0:
            require(not active or paused, "unexpected feedback pause failure")
        elif op == 0xD5:
            require(not active or not paused, "unexpected feedback resume failure")
        else:
            require(not active, "unexpected feedback end failure")
        self.probe_error_query(name, fmt, args, code)
        require(state() == (active, paused, bound), "failed call changed transform feedback state")

    def feedback_varying(self):
        s, c = self.s, self.ctx
        program, index, limit, length_ptr, size_ptr, type_ptr, name_ptr, errors = s.get(
            "III5Q"
        )
        require(
            program in c.objects
            and index < 256
            and 0 < limit <= 4096
            and size_ptr
            and type_ptr
            and name_ptr,
            "invalid transform feedback varying query",
        )
        if errors:
            require(errors == 1 and limit == 32 and length_ptr, "invalid varying query probe")
            obj = c.objects[program]
            if c.fn("glIsProgram", "u", B)(obj):
                count = I(-1)
                c.fn("glGetProgramiv", "uup")(obj, 0x8C83, C.byref(count))
                require(index == count.value, "unexpected varying index")
            else:
                require(index == 0 and not c.fn("glIsShader", "u", B)(obj), "expected deleted program")
            # The failed query has no output fields. Use local scratch storage.
            args = (obj, index, limit, C.byref(I()), C.byref(I()), C.byref(U()), C.create_string_buffer(limit))
            self.probe_error_query("glGetTransformFeedbackVarying", "uuipppp", args, 0x501)
            return
        expected_length = s.blob(4, 4) if length_ptr else None
        expected_size = s.blob(4, 4)
        expected_type = s.blob(4, 4)
        expected_name = s.blob(limit=limit)
        require(len(expected_name) == limit, "transform feedback name extent")
        length, size, typ = I(), I(), U()
        name = C.create_string_buffer(limit)
        c.fn("glGetTransformFeedbackVarying", "uuipppp")(
            c.objects[program],
            index,
            limit,
            C.byref(length),
            C.byref(size),
            C.byref(typ),
            name,
        )
        # Bytes beyond the first NUL in the caller's name buffer are undefined.
        require(
            (not length_ptr or bytes(length) == expected_length)
            and bytes(size) == expected_size
            and bytes(typ) == expected_type
            and 0 <= length.value < limit
            and name.raw[: length.value + 1] == expected_name[: length.value + 1],
            "transform feedback varying differs",
        )

    def link_interface(self, arrays=None):
        """The link packet ends with tagged uniform/attribute/block tables."""
        s = self.s
        attributes = []
        while section := s.get():
            require(
                section in (0x44E, 0x44F, 0x450, 0x451), "unknown link metadata section"
            )
            count = s.get("Q")
            require(count <= 256, "too many shader interface declarations")
            for _ in range(count):
                name = s.blob(limit=4096)
                if section in (0x450, 0x451):
                    _binding, _size, _stages, fields = s.get("IIIQ")
                    require(
                        fields <= (256 if section == 0x450 else 128),
                        "too many fields per uniform or storage block",
                    )
                    if section == 0x450:
                        s.take(20 * fields)
                    else:
                        for _ in range(fields):
                            s.take(4)
                            s.blob(limit=4096)
                            s.take(32)
                elif section == 0x44E:
                    kind, locations = s.get("IQ")
                    require(locations <= 65536, "too many GL uniform locations")
                    slots = s.take(locations * 4)
                    if arrays is not None and locations > 1:
                        arrays[name] = (kind, slots)
                else:
                    _kind, length, location = s.get("III")
                    # Built-in vertex inputs such as gl_InstanceID have no bindable location.
                    if location == 0xFFFFFFFF and name.startswith(b"gl_"):
                        continue
                    require(length == 1 and location < 32, "attribute shape")
                    require(name and b"\0" not in name, "invalid link attribute name")
                    attributes.append((location, name))
        return attributes

    def link_matches(self, program, attributes):
        c = self.ctx
        status = I()
        c.fn("glGetProgramiv", "uup")(program, 0x8B82, C.byref(status))
        require(status.value == 1, "GLES program link failed")
        return all(
            c.fn("glGetAttribLocation", "up", I)(program, name) == slot
            for slot, name in attributes
        )

    def failed_link(self, key, program):
        """A rejected link has a diagnostic instead of the interface tables."""
        s, c = self.s, self.ctx
        expected = s.blob(limit=(1 << 20) - 1)
        require(expected and b"\0" not in expected, "invalid program link diagnostic")
        s.tag(0)
        c.program_binary = None
        c.fn("glLinkProgram", "u")(program)
        info = c.fn("glGetProgramiv", "uup")
        status, size = I(-1), I()
        info(program, 0x8B82, C.byref(status))
        require(status.value == 0, "GLES program unexpectedly linked")
        info(program, 0x8B84, C.byref(size))
        require(size.value == len(expected) + 1, "program link log length mismatch")
        data = C.create_string_buffer(size.value)
        written = I()
        c.fn("glGetProgramInfoLog", "uipp")(program, size.value, C.byref(written), data)
        require(written.value == len(expected) and data.raw == expected + b"\0",
                "program link diagnostic mismatch")
        # A failed relink leaves the currently installed executable in use.
        if c.bound_program != key:
            self.reset_uniforms(key, program)

    def program_binary(self, op):
        """Only reload the same program from a verified, locally exported binary."""
        s, c = self.s, self.ctx
        key = s.get()
        program = c.objects.get(key)
        require(program, "unknown GLES binary program")
        is_program = c.fn("glIsProgram", "u", B)(program)

        def reject(name, fmt, args, expected):
            require(s.get() == expected and
                    s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, expected),
                    "missing or inconsistent program binary error")
            self.buffer_probe_error(name, fmt, args, expected)

        if op == 0xBB:  # glGetProgramBinary
            require(is_program, "unknown GLES binary program")
            capacity, length_ptr, format_ptr, data_ptr, errors = s.get("I4Q")
            if errors:
                require(errors == 1 and length_ptr and format_ptr and data_ptr and capacity <= 16 << 20,
                        "invalid rejected program binary export")
                size, linked = I(-1), I(-1)
                query = c.fn("glGetProgramiv", "uup")
                query(program, 0x8B82, C.byref(linked))
                query(program, 0x8741, C.byref(size))
                # PVR can report a zero length even for a linked Mesa program.
                # Validate each call actually present against the live size.
                require((linked.value == 0 and not capacity) or
                        (linked.value == 1 and size.value > 0 and capacity in (0, size.value - 1)),
                        "unexpected program binary capacity")
                args = (program, capacity, C.byref(I()), C.byref(U()), C.create_string_buffer(max(1, capacity)))
                reject("glGetProgramBinary", "uippp", args, 0x502)
                return
            require(
                length_ptr
                and format_ptr
                and data_ptr
                and not errors
                and 0 < capacity <= 16 << 20,
                "invalid program binary export",
            )
            length, fmt = s.get("II")
            expected = s.blob(limit=capacity)
            require(
                fmt == 0x875F and length == capacity == len(expected),
                "invalid Mesa program binary format or size",
            )
            size = I()
            c.fn("glGetProgramiv", "uup")(program, 0x8741, C.byref(size))
            require(size.value == length, "Mesa program binary length differs")
            actual, binary_format = I(), U()
            data = C.create_string_buffer(capacity)
            c.fn("glGetProgramBinary", "uippp")(
                program, capacity, C.byref(actual), C.byref(binary_format), data
            )
            require(
                actual.value == length
                and binary_format.value == fmt
                and data.raw == expected,
                "Mesa program binary differs from capture",
            )
            c.program_binary = (program, fmt, data.raw)
            return
        # glProgramBinary. Never submit an archive-provided binary to the driver.
        fmt, ptr = s.get("IQ")
        require(ptr and c.program_binary is not None, "missing local program binary")
        recorded = s.blob()
        length, errors = s.get("IQ")
        origin, local_format, data = c.program_binary
        if errors:
            require(errors == 1 and length == len(data) and recorded == data,
                    "rejected program binary differs from local export")
            if fmt == 0xFFFFFFFF:
                require(is_program, "invalid binary format probe target")
                expected = 0x500
            else:
                require(not is_program and fmt == local_format and c.fn("glIsShader", "u", B)(program),
                        "invalid binary shader probe target")
                expected = 0x502
            reject("glProgramBinary", "uupi", (program, fmt, data, length), expected)
            return
        require(
            is_program
            and program == origin
            and fmt == local_format
            and length == len(data)
            and recorded == data,
            "program binary does not match local export",
        )
        s.tag(2)
        s.tag(0x44C)
        attributes = self.link_interface()
        c.program_binary = None
        c.fn("glProgramBinary", "uupi")(program, local_format, data, length)
        require(
            self.link_matches(program, attributes), "program binary attribute mismatch"
        )
        self.reset_uniforms(key, program)

    def copy_texture(self, op):
        name, fmt = {
            0x17: ("glCopyTexImage2D", "uiuiiiii"),
            0x18: ("glCopyTexSubImage2D", "uiiiiiii"),
            0x9E: ("glCopyTexSubImage3D", "uiiiiiiii"),
        }[op]
        sub = op != 0x17
        args = self.s.get(fmt.replace("u", "I"))
        errors = self.s.get("Q")
        target, level = args[:2]
        # Subimage offsets precede the source rectangle in both dimensions.
        offsets = args[2:-4] if sub else ()
        w, h = args[-2:] if sub else args[5:7]
        cube = 0x8515 <= target <= 0x851A
        if op == 0x9E:
            require(max(*offsets, w, h) <= 8192, "unsafe 3D texture copy")
            valid_target = target in (0x806F, 0x8C1A, 0x9009)
        else:
            valid_target = target == 0x0DE1 or cube
        if not errors:
            # Copy directly from the current read framebuffer. Subimage copies
            # update a region of the existing level, never its allocation.
            require(op != 0x9E and valid_target and 0 <= level <= 14
                    and 0 < w <= 8192 and 0 < h <= 8192
                    and (sub or (args[2] in (0x1906, 0x1907, 0x1908, 0x1909, 0x190A)
                                 and args[7] == 0 and (not cube or w == h))),
                    "expected a single texture copy error for invalid arguments")
            c = self.ctx
            live = c.binding(0x8514 if cube else 0x8069)
            require(live and live in c.textures.values(), "missing texture copy destination")
            x, y = args[4:6] if sub else args[3:5]
            width, height = c.color_extent()
            require(0 <= x <= width - w and 0 <= y <= height - h,
                    "texture copy outside read framebuffer")
            limit = c.binding(0x851C if cube else 0x0D33) >> level
            require(max(w, h) <= limit, "texture copy exceeds mip limit")
            if sub:
                dx, dy = offsets
                width, height = c.levels_2d.get(live, {}).get(level, (limit, limit))
                require(0 <= dx <= width - w and 0 <= dy <= height - h,
                        "texture copy outside destination")
            c.fn(name, fmt)(*args)
            if not sub and not cube:
                c.check()
                c.levels_2d.setdefault(live, {})[level] = w, h
            return
        require(errors == 1, "expected a single texture copy error")
        expected = self.s.get()
        # A max-size probe must exceed the live limit before we let a
        # potentially allocating call through the normal texture size cap.
        if max(w, h) > 8192:
            limit = self.ctx.binding(0x851C if cube else 0x0D33)
            require(expected == 0x501 and 0 < limit < max(w, h), "unsafe texture copy size")
        if not valid_target or (not sub and not args[2]):
            allowed = (0x500,)
        elif (min(level, w, h, *offsets) < 0
              or (not sub and (args[7] or (cube and w != h)))):
            allowed = (0x501,)
        else:
            # Level limits, destination extent and read FBO state depend
            # on the current context. Verify each actual error on the driver.
            allowed = (0x501, 0x502, 0x506)
        require(expected in allowed, "invalid texture copy error")
        self.buffer_probe_error(name, fmt, args, expected)

    def texture_immutable(self, target):
        immutable = I(-1)
        self.ctx.fn("glGetTexParameteriv", "uup")(target, 0x912F, C.byref(immutable))
        self.ctx.check()
        return immutable.value

    def storage_error(self, args, error):
        """Validate storage failures without replacing the existing mip levels."""
        c = self.ctx
        target, levels, internal, w, h = args[:5]
        volume = len(args) == 6
        d = args[5] if volume else 1
        require(0 <= w <= 8192 and 0 <= h <= 8192 and 0 <= d <= 2048
                and w * h * d <= 64 << 20 and 0 <= levels <= 15,
                "texture storage extent")
        bindings = ({0x806F: 0x806A, 0x8C1A: 0x8C1D, 0x9009: 0x900A} if volume
                    else {0xDE1: 0x8069, 0x8513: 0x8514})
        if target not in bindings or internal in (0, 0x8D99):  # GL_NONE, GL_RGBA_INTEGER
            expected = 0x500
        elif not min(levels, w, h, d):
            expected = 0x501
        else:
            # Excess levels, object zero and an already immutable texture
            # all fail with INVALID_OPERATION. Only a 3D volume shrinks in Z.
            extent = max(w, h, d) if target == 0x806F else max(w, h)
            if levels <= extent.bit_length() and c.binding(bindings[target]):
                require(self.texture_immutable(target) == 1, "expected immutable texture storage")
            expected = 0x502
        require(error == expected, "unexpected texture storage error")
        name, fmt = ("glTexStorage3D", "uiuiii") if volume else ("glTexStorage2D", "uiuii")
        self.buffer_probe_error(name, fmt, args, expected)

    def image(self, op):
        s, c = self.s, self.ctx
        if op in (0x133, 0x165, 0x325):
            target, samples, internal, w, h = s.get("5I")
            array = op in (0x165, 0x325)  # ES 3.2 core and OES multisample arrays
            layers = s.get() if array else 1
            fixed, errors = s.get("IQ")
            require(target == (0x9102 if array else 0x9100)
                    and fixed in (0, 1) and samples <= 64
                    and 0 < w <= 8192 and 0 < h <= 8192 and 0 < layers <= 2048
                    and w * h * layers * max(1, samples) <= 64 << 20,
                    "invalid multisample texture storage")
            if errors:
                expected = 0x502 if samples else 0x501
                require(not array and errors == 1, "invalid multisample storage error")
                self.check_probe_error("glTexStorage2DMultisample", expected)
                if samples:
                    # GL_SAMPLES is returned in descending order for this format.
                    limit = I()
                    c.check()
                    c.fn("glGetInternalformativ", "uuuip")(target, internal, 0x80A9, 1, C.byref(limit))
                    c.check()
                    require(0 < limit.value < samples, "expected excessive sample count")
                self.buffer_probe_error("glTexStorage2DMultisample", "uiuiib",
                                        (target, samples, internal, w, h, fixed), expected)
                return
            require(samples, "invalid multisample texture storage")
            if array:
                c.fn("glTexStorage3DMultisample", "uiuiiib")(target, samples, internal, w, h, layers, fixed)
            else:
                c.fn("glTexStorage2DMultisample", "uiuiib")(target, samples, internal, w, h, fixed)
            return
        if op in (0x21E, 0x21F, 0xDB, 0xDC):
            storage_3d = op in (0xDC, 0x21F)  # core and EXT_texture_storage
            args = s.get("IiIiii" if storage_3d else "IiIii")
            errors = s.get("Q")
            if errors:
                require(errors == 1, "multiple texture storage errors")
                self.storage_error(args, s.get())
                return
            target, levels, internal, w, h = args[:5]
            d = args[5] if storage_3d else 1
            require(
                0 < w <= 8192
                and 0 < h <= 8192
                and 0 < d <= 2048
                and w * h * d <= 64 << 20
                and 1 <= levels <= 15,
                "texture storage extent",
            )
            if storage_3d:
                # Array layers stay constant at every mip level.
                extent = max(w, h, d) if target == 0x806F else max(w, h)
                require(levels <= extent.bit_length(), "invalid 3D texture mip count")
                c.fn("glTexStorage3D", "uiuiii")(target, levels, internal, w, h, d)
            else:
                require(levels <= max(w, h).bit_length(), "invalid 2D texture mip count")
                c.fn("glTexStorage2D", "uiuii")(target, levels, internal, w, h)
            # A layer attached to the read FBO has the mip's XY extent,
            # independently of both the layer index and the EGL surface.
            if target == (0x8C1A if storage_3d else 0x0DE1):
                live = c.binding(0x8C1D if storage_3d else 0x8069)
                if live:
                    # Preserve references held by existing FBO attachments.
                    images = c.levels_2d.setdefault(live, {})
                    images.clear()
                    for level in range(levels):
                        images[level] = max(1, w >> level), max(1, h >> level)
            return
        elif op in (105, 0xDA, 0x6E, 0xDD):
            name, argspec = {
                105: ("TexImage2D", "uiiiiiuu"),
                0xDA: ("TexImage3D", "uiiiiiiuu"),
                0x6E: ("TexSubImage2D", "uiiiiiuu"),
                0xDD: ("TexSubImage3D", "uiiiiiiiuu"),
            }[op]
            args = s.get(argspec.replace("u", "I"))
            w, h, d = {
                105: (args[3], args[4], 1),
                0xDA: (args[3], args[4], args[5]),
                0x6E: (args[4], args[5], 1),
                0xDD: (args[5], args[6], args[7]),
            }[op]
            token = s.get("Q")
            data = None
            # NULL texture allocation consumes no client pixels. With a PBO,
            # however, zero is a real byte offset, so still enforce the layout.
            unpack = c.bindings.get(0x88EC)
            if token or unpack:
                require(not c.unpack_offsets, "nontrivial texture unpack layout")
            if unpack:
                if token:
                    require(not s.blob(), "unexpected pixel buffer payload")
                data = token
            if unpack or not token:
                count = s.get("Q")
                if count:
                    require(count == 1, "unexpected texture error count")
                    self.image_upload_error(name, argspec, args, (w, h, d), data, s.get())
                    return
            require(
                0 <= w <= 8192 and 0 <= h <= 8192 and 0 <= d <= 2048 and w * h * d <= 64 << 20,
                "texture extent",
            )
            if (token and not unpack) or (unpack and op in (0xDA, 0xDD)):
                fmt, kind = args[-2:]
                if fmt == 0x1901:
                    require(kind == 0x1401, "invalid stencil upload type")
                if kind == 0x8D61:  # GL_HALF_FLOAT_OES
                    require(fmt in (0x1906, 0x1909, 0x190A, 0x1907, 0x1908),
                            "invalid half-float OES upload format")
                    kind = 0x140B  # Same component width. Dispatch with the original args.
                packed = {
                    0x8363: 2,
                    0x8033: 2,
                    0x8034: 2,
                    0x8368: 4,
                    0x84FA: 4,
                    0x8C3B: 4,
                    0x8C3E: 4,
                    0x8DAD: 8,
                }
                units = {
                    0x1901: 1,  # GL_STENCIL_INDEX
                    0x1903: 1,
                    0x1902: 1,
                    0x1906: 1,
                    0x1909: 1,
                    0x8D94: 1,
                    0x190A: 2,
                    0x8227: 2,
                    0x8228: 2,
                    0x1907: 3,
                    0x8D98: 3,
                    0x1908: 4,
                    0x8D99: 4,
                    0x80E1: 4,
                }
                size = packed.get(kind) or units.get(fmt, 0) * {
                    0x1400: 1,
                    0x1401: 1,
                    0x1402: 2,
                    0x1403: 2,
                    0x1404: 4,
                    0x1405: 4,
                    0x1406: 4,
                    0x140B: 2,
                }.get(kind, 0)
                require(size, "unknown texture pixel format")
                stride = (w * size + c.unpack_alignment - 1) & -c.unpack_alignment
                extent = (h * d - 1) * stride + w * size if h and d else 0
                if unpack:
                    require(c.binding(0x88EF) and token + extent <= c.buffer_sizes.get(unpack, 0),
                            "3D texture PBO range")
                else:
                    data = s.blob(limit=128 << 20)
                    require(extent <= len(data) <= h * d * stride, "texture upload extent")
                    require(not s.get("Q"), "recorded texture upload error")
            elif not unpack:
                require(op in (105, 0xDA) or w * h * d == 0, "missing texture subimage payload")
            c.fn("gl" + name, argspec + "p")(*args, data)
            if op == 105 and args[0] == 0x0DE1:
                live = c.binding(0x8069)  # GL_TEXTURE_BINDING_2D
                if live:
                    c.levels_2d.setdefault(live, {})[args[1]] = w, h
            return
        elif op in (0x15, 0x16, 0x9B, 0x9C):
            require(not c.unpack_offsets, "nontrivial texture unpack layout")
            name, fmt = {
                0x15: ("CompressedTexImage2D", "uiuiiii"),
                0x16: ("CompressedTexSubImage2D", "uiiiiiui"),
                0x9B: ("CompressedTexImage3D", "uiuiiiii"),
                0x9C: ("CompressedTexSubImage3D", "uiiiiiiiui"),
            }[op]
            args = s.get(fmt.replace("u", "I"))
            token = s.get("Q")
            if op == 0x15 and not token:
                return self.compressed_image_2d_null(args)
            unpack = c.bindings.get(0x88EC)
            size = args[-1]
            require(size <= 128 << 20 and (not token or size >= 0), "oversized compressed texture")
            if unpack:
                if token:
                    require(not s.blob(limit=0), "unexpected compressed PBO payload")
                data = token
            else:
                data = s.blob(limit=128 << 20) if token else None
                require(not token or len(data) == size, "compressed texture length")
            count = s.get("Q")
            if count:
                require(count == 1 and op != 0x15, "recorded compressed texture error")
                self.compressed_upload_error(op, "gl" + name, fmt + "p", args, data, s.get())
                return
            require(size >= 0, "negative compressed texture size")
            if op in (0x9B, 0x9C):
                w, h, d = args[3:6] if op == 0x9B else args[5:8]
                require(args[0] in (0x806F, 0x8C1A, 0x9009) and 0 <= w <= 8192
                        and 0 <= h <= 8192 and 0 <= d <= 2048 and (op != 0x9B or args[6] == 0),
                        "invalid compressed texture dimensions")
            if unpack:
                require(token + size <= c.buffer_sizes.get(unpack, 0), "compressed PBO range")
            elif op in (0x16, 0x9C):
                require(token or not size, "compressed texture length")
            c.fn("gl" + name, fmt + "p")(*args, data)
            return
        elif op in (0x5E, 0xD4):
            if op == 0x5E:
                args = s.get("IIii")
                name, fmt = "glRenderbufferStorage", "uuii"
            else:
                args = s.get("IiIii")
                name, fmt = "glRenderbufferStorageMultisample", "uiuii"
            # FBO completeness probes deliberately request invalid formats.
            # PVR stores the error inline, before the next command.
            errors = s.get("Q")
            require(errors <= 1, "multiple renderbuffer storage errors")
            expected = s.get() if errors else 0
            require(not errors or expected, "empty renderbuffer storage error")
            if op == 0xD4:
                target, samples, _, w, h = args
                require(samples <= 64, "multisample extent")
                if min(samples, w, h) < 0 or max(w, h) > 8192:
                    # Negative values and dimensions beyond the driver's
                    # limit are rejected without allocating any storage.
                    require(expected == 0x501 and target == 0x8D41, "multisample extent")
                    if max(w, h) > 8192:
                        limit = c.binding(0x84E8)  # GL_MAX_RENDERBUFFER_SIZE
                        require(0 < limit < max(w, h), "multisample extent")
                    self.buffer_probe_error(name, fmt, args, expected)
                    return
            # Zero width or height is legal and queryable. It cannot by
            # itself justify a recorded GL_INVALID_VALUE.
            minimum = 1 if errors else 0
            if op == 0x5E and not all(minimum <= n <= 4096 for n in args[2:]):
                # Never permit a recorded error to authorize a large allocation.
                # The live driver must also reject this signed extent.
                require(expected == 0x501 and args[0] == 0x8D41, "renderbuffer extent")
                limit = c.binding(0x84E8)  # GL_MAX_RENDERBUFFER_SIZE
                require(limit and any(n < 0 or n > limit for n in args[2:]), "renderbuffer extent")
                self.buffer_probe_error(name, fmt, args, expected)
                return
            c.fn(name, fmt)(*args)
            require(
                c.fn("glGetError", "", U)() == expected,
                "renderbuffer storage error differs from capture",
            )
            return
        elif op in (0x2E, 0x2F, 0xAC, 0x1AF):
            target, attachment = s.get("II")
            kind = s.get() if op in (0x2E, 0x2F) else None
            obj = s.get()
            texture = op != 0x2E
            level = s.get("i") if texture else None
            layer = s.get("i") if op == 0xAC else None
            errors = s.get("Q")
            require(errors <= 1, "multiple framebuffer attachment errors")
            expected = s.get() if errors else 0
            require(not errors or expected in (0x500, 0x501, 0x502), "invalid attachment error")
            objects = c.textures if texture else c.rbos
            if obj and obj not in objects:
                # Replay a nonexistent name only for an explicitly rejected attachment.
                live = 0xFFFFFFFF
                query = "glIsTexture" if texture else "glIsRenderbuffer"
                require(expected and live not in objects.values() and not c.fn(query, "u", B)(live),
                        "unknown attachment")
            else:
                live = objects.get(obj, 0)
            if op == 0xAC:
                name, fmt = "glFramebufferTextureLayer", "uuuii"
                args = (target, attachment, live, level, layer)
            elif op == 0x1AF:
                name, fmt, args = "glFramebufferTexture", "uuui", (target, attachment, live, level)
            elif texture:
                name, fmt = "glFramebufferTexture2D", "uuuui"
                args = (target, attachment, kind, live, level)
            else:
                name, fmt = "glFramebufferRenderbuffer", "uuuu"
                args = (target, attachment, kind, live)
            if expected:
                self.buffer_probe_error(name, fmt, args, expected)
                return
            c.fn(name, fmt)(*args)
            c.check()
            tracked = live in c.levels_2d if op == 0x1AF else op == 0xAC or (texture and kind == 0x0DE1)
            c.attach_2d(target, attachment, live if tracked else 0)
            return
        elif op == 14:
            target, errors = s.get("IQ")
            if errors:
                require(target in (0xFFFFFFFF, 0x8D41) and errors == 1
                        and s.get("II") == (0x500, 0), "invalid framebuffer status error")
                self.buffer_probe_error("glCheckFramebufferStatus", "u", (target,), 0x500, U)
            else:
                s.tag(c.fn("glCheckFramebufferStatus", "u", U)(target))
            return
        s.take(8)

    def image_upload_error(self, name, argspec, args, extent, data, expected):
        """Validate a rejected NULL upload or PBO offset before calling Mesa."""
        c = self.ctx
        target, level = args[:2]
        fmt, kind = args[-2:]
        w, h, d = extent
        sub = name.startswith("TexSub")
        volume = name.endswith("3D")
        x, y = args[2:4] if sub else (0, 0)
        z = args[4] if sub and volume else 0
        internal_format, border = (0, 0) if sub else (args[2], args[-3])
        face = 0x8515 <= target <= 0x851A
        if volume:
            require(target in (0, 0xDE1, 0x806F, 0x8C1A, 0x9009), "unexpected 3D target")
        else:
            require(target in (0, 0xDE1) or face, "unexpected 2D target")
        # Only a true 3D texture shrinks along Z. Array depth is capped
        # independently by MAX_ARRAY_TEXTURE_LAYERS at every mip level.
        cube = face or target == 0x9009
        limit = c.binding(0x8073 if target == 0x806F else 0x851C if cube else 0x0D33)
        layers = c.binding(0x88FF) if target in (0x8C1A, 0x9009) else limit
        require(limit > 0 and layers > 0 and max(x, y) <= 8192 and z <= 2048,
                "unsafe texture probe extent")
        bounded = max(w, h) <= 8192 and d <= 2048 and w * h * d <= 64 << 20
        valid_level = 0 <= level < limit.bit_length()
        mip_limit = limit >> level if valid_level else 0
        mip_depth = mip_limit if target == 0x806F else layers
        key = c.bindings.get(0x88EC)
        # Permit a max+1 probe only when it cannot allocate on this driver.
        require(bounded or (not key and not sub and expected == 0x501
                            and max(w, h) <= limit + 1 and d <= layers + 1
                            and (max(w, h) > limit or d > layers)), "unsafe texture probe extent")
        mapped = key and c.mapped and c.mapped[0] == 0x88EC
        capacity = c.buffer_sizes.get(key, 0)
        if key:
            # A nonzero token can only be passed to GL as a real buffer offset.
            require(c.binding(0x88EF) and 0 <= data <= 128 << 20 and fmt == 0x1908
                    and kind in (0x1401, 0x8033, 0x8034) and 0 < min(w, h, d)
                    and max(w, h) <= 8192 and not c.unpack_offsets, "unsafe unpack probe")
            size = 4 if kind == 0x1401 else 2
            stride = (w * size + c.unpack_alignment - 1) & -c.unpack_alignment
            require(mapped or (size == 2 and data % 2)
                    or data + stride * (h * d - 1) + w * size > capacity, "valid unpack transfer")
            reason = 0x502
        elif not target or (volume and target == 0xDE1) or not kind or fmt in (0, 4):
            reason = 0x500
        elif (not valid_level or min(w, h, d, x, y, z) < 0 or border
              or (not sub and (not internal_format or max(w, h) > mip_limit or d > mip_depth
                               or (cube and w != h) or (target == 0x9009 and d % 6)))):
            reason = 0x501
        elif (name == "TexImage2D" and internal_format == fmt
              and fmt in (0x8C40, 0x8C42) and kind == 0x1401):  # EXT_sRGB
            reason = 0x500
        elif ((target == 0x806F and fmt in (0x1902, 0x84F9))
              or (fmt == 0x1908 and kind == 0x8363)
              or (fmt == 0x1907 and kind in (0x8033, 0x8034, 0x8368))
              or (name == "TexImage2D" and (internal_format, fmt, kind) in (
                  (0x1907, 0x1907, 0x8C3B), (0x81A7, 0x1902, 0x1405)))
              or (internal_format == 0x1907 and fmt == 0x1908)
              or (internal_format, fmt, kind) == (0x8D70, 0x8D99, 0x1404)):
            reason = 0x502
        else:
            # Passing NULL for an in-bounds subimage may dereference it.
            # Check the actual image before replaying a storage-dependent error.
            require(sub and (volume or target == 0xDE1), "unexpected texture probe")
            query = c.fn("glGetTexLevelParameteriv", "uiup")
            width, height, depth, internal = I(), I(), I(1), I()
            for field, value in ((0x1000, width), (0x1001, height), (0x1003, internal)):
                query(target, level, field, C.byref(value))
            if volume:
                query(target, level, 0x8071, C.byref(depth))
            if internal.value in (0x1908, 0x8058) and (fmt, kind) in (
                    (0x8D99, 0x1405), (0x1907, 0x1406)):
                reason = 0x502
            else:
                require(min(width.value, height.value, depth.value) > 0
                        and (x + w > width.value or y + h > height.value or z + d > depth.value),
                        "in-bounds null subimage")
                reason = 0x501
        require(expected == reason, "unexpected texture probe error")
        self.unpack_probe_error("gl" + name, argspec + "p", (*args, data), expected, mapped, capacity)

    def compressed_upload_error(self, op, name, sig, args, data, expected):
        """Check failed ETC2/EAC array uploads and subimages before passing NULL."""
        c = self.ctx
        target, level, size = args[0], args[1], args[-1]
        if op == 0x9B:
            fmt, w, h, d, border = args[2:-1]
            x = y = z = 0
        else:
            border = 0
            if op == 0x16:
                x, y, w, h, fmt = args[2:-1]
                z, d = 0, 1
            else:
                x, y, z, w, h, d, fmt = args[2:-1]
        face = 0x8515 <= target <= 0x851A
        limit = c.binding(0x851C if face or target == 0x9009 else 0x0D33)
        layers = c.binding(0x88FF) if target in (0x8C1A, 0x9009) else 1
        require(limit and layers and max(x, y, z) <= 8192 and
                (max(w, h) <= 8192 or (op == 0x9B and max(w, h) == limit + 1)) and
                (d <= 2048 or (op == 0x9B and d == layers + 1)),
                "unsafe compressed probe extent")
        key = c.bindings.get(0x88EC)
        capacity = c.buffer_sizes.get(key, 0)
        mapped = key and c.mapped and c.mapped[0] == 0x88EC
        if key:
            require(data == 0 and c.binding(0x88EF) == c.buffers.get(key) and size > 0
                    and (mapped or size > capacity),
                    "invalid compressed unpack probe")
        cube = op == 0x9B and target == 0x9009 and w != h
        require(data is None or key or cube, "unexpected compressed client probe")
        if cube:
            # With the ES 3.1 override Mesa rejected the target before
            # checking imageSize. ES 3.2 checks the ETC2 block count first.
            required = ((w + 3) // 4) * ((h + 3) // 4) * d * 8
            require(not key and fmt == 0x9274 and min(w, h, d) > 0 and d % 6 == 0
                    and size >= required,
                    "invalid compressed cube probe")
            version = c.binding(0x821B), c.binding(0x821C)
            reason = 0x501 if version >= (3, 2) and size != required else 0x502
        elif not target or (op == 0x9B and (face or fmt in (0, 0x8058))):
            reason = 0x500
        elif (not 0 <= level < limit.bit_length() or min(x, y, z, w, h, d, size) < 0 or border
              or (op == 0x9B and (max(w, h) > limit >> level or d > layers))):
            reason = 0x501
        else:
            require(0x9270 <= fmt <= 0x9279, "unexpected compressed probe format")
            block = 16 if fmt in (0x9272, 0x9273, 0x9278, 0x9279) else 8
            if size != ((w + 3) // 4) * ((h + 3) // 4) * d * block:
                reason = 0x501
            elif key or (op == 0x9C and target == 0x806F):
                # ETC2/EAC cannot be used with GL_TEXTURE_3D.
                reason = 0x502
            else:
                require((op, target) in ((0x16, 0xDE1), (0x9C, 0x8C1A)),
                        "unexpected compressed upload")
                query = c.fn("glGetTexLevelParameteriv", "uiup")

                def field(pname):
                    value = I()
                    query(target, level, pname, C.byref(value))
                    return value.value

                width, height = field(0x1000), field(0x1001)
                depth = field(0x8071) if op == 0x9C else 1
                internal = field(0x1003)
                c.check()
                require(min(width, height, depth) > 0 and 0x9270 <= internal <= 0x9279,
                        "missing compressed subimage storage")
                if x + w > width or y + h > height or z + d > depth:
                    reason = 0x501
                else:
                    require(internal != fmt or x % 4 or y % 4 or
                            (w % 4 and x + w != width) or (h % 4 and y + h != height),
                            "in-bounds compressed subimage")
                    reason = 0x502
        require(expected == reason, "unexpected compressed texture error")
        self.unpack_probe_error(name, sig, (*args, data), expected, mapped, capacity)

    def compressed_image_2d_null(self, args):
        """Validate null data (or unpack buffer offset zero) before replaying a probe."""
        s, c = self.s, self.ctx
        t, level, fmt, w, h, border, size = args
        name, sig = "glCompressedTexImage2D", "uiuiiiip"
        count = s.get("Q")
        if not count:
            require(0 <= size <= 128 << 20, "oversized compressed texture")
            c.fn(name, sig)(*args, None)
            return
        require(count == 1, "unexpected compressed texture error count")
        expected = s.get()
        face = 0x8515 <= t <= 0x851A
        limit = c.binding(0x851C if face else 0x0D33)
        # A deliberately oversized level has no payload. Never waive the
        # upload limit for a level the current driver could actually allocate.
        require(size <= 128 << 20 or max(w, h) > limit, "oversized compressed texture")
        key = c.bindings.get(0x88EC)
        capacity = c.buffer_sizes.get(key, 0)
        mapped = key and c.mapped and c.mapped[0] == 0x88EC
        if (not face and t != 0xDE1) or fmt in (0, 0x1908, 0x8814):
            reason = 0x500
        elif (not 0 <= level < limit.bit_length() or min(w, h, size) < 0 or border
              or max(w, h) > limit >> level or (face and w != h)):
            reason = 0x501
        else:
            if 0x9270 <= fmt <= 0x9279:  # EAC / ETC2
                block = 16 if fmt in (0x9272, 0x9273, 0x9278, 0x9279) else 8
                invalid = size != ((w + 3) // 4) * ((h + 3) // 4) * block
            else:
                require(0x93B0 <= fmt <= 0x93BD or 0x93D0 <= fmt <= 0x93DD,
                        "unexpected compressed probe format")
                invalid = size % 16 or (w == h == 1 and size != 16)
            require(invalid or (key and (mapped or size > capacity)), "valid compressed upload")
            reason = 0x501 if invalid else 0x502
        require(expected == reason, "unexpected compressed texture error")
        self.unpack_probe_error(name, sig, (*args, None), expected, mapped, capacity)

    def unpack_probe_error(self, name, sig, args, expected, mapped, capacity):
        c = self.ctx
        # The player normally postpones write mappings until glUnmapBuffer.
        if mapped:
            _, base, length, access = c.mapped
            require(access == 2 and base + length <= capacity, "invalid unpack mapping")
            require(c.fn("glMapBufferRange", "uqqu", P)(*c.mapped), "unpack remap failed")
        try:
            self.buffer_probe_error(name, sig, args, expected)
        finally:
            if mapped:
                require(c.fn("glUnmapBuffer", "u", B)(0x88EC), "unpack unmap failed")

    def patch_buffer(self, target, offset, source):
        key = self.ctx.bindings.get(target)
        data = self.ctx.buffer_data.get(key)
        if data is None and target not in (0x8892, 0x8893, 0x8F3F):
            return
        require(
            data is not None and 0 <= offset and offset + len(source) <= len(data),
            "vertex or index upload range",
        )
        if not isinstance(data, bytearray):
            data = bytearray(data)
            self.ctx.buffer_data[key] = data
        data[offset : offset + len(source)] = source
        self.ctx.index_bounds.pop(key, None)

    def replay_map_pair(self, target, offset, length, access, *, check_unmap, initial=None):
        """Apply a contiguous map/unmap pair and return the bytes transferred."""
        s, c = self.s, self.ctx
        writing = bool(access & 2)
        # The vendor may also have recorded the application's error check.
        if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
            require(s.get("IQI") == (0x0200003C, 0, 0), "recorded buffer map error")
        require(s.get() in (0x02000311, 0x020000EE) and s.get() == target, "invalid buffer unmap")
        upload = s.blob(limit=length if writing else 0)
        require(len(upload) == (length if writing else 0) and s.get("QI") == (0, 1),
                "invalid buffer unmap data or status")
        if check_unmap and s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
            require(s.get("IQI") == (0x0200003C, 0, 0), "recorded buffer unmap error")
        ptr = c.fn("glMapBufferRange", "uqqu", P)(target, offset, length, access)
        require(ptr, "buffer map failed")
        try:
            if access == 3:
                require(C.string_at(ptr, length) == initial, "mapped buffer input differs")
            if writing:
                C.memmove(ptr, upload, length)
                return upload
            return C.string_at(ptr, length)
        finally:
            require(c.fn("glUnmapBuffer", "u", B)(target), "buffer unmap failed")

    def read_write_buffer(self, target, offset, length, token, captured):
        """Validate a read/modify/write against both the recorded store and the live mapping."""
        c = self.ctx
        key = c.bindings.get(target)
        data = c.buffer_data.get(key)
        require(target in HOST_MAP_TARGETS and key and token and c.pack_read is None
                and data is not None and offset + length <= len(data) == c.buffer_sizes.get(key)
                and len(captured) == length and captured == data[offset:offset + length],
                "invalid read/write buffer mapping")
        upload = self.replay_map_pair(target, offset, length, 3, check_unmap=True, initial=captured)
        self.patch_buffer(target, offset, upload)
        return upload

    def read_uploaded_buffer(self, target, offset, length, access, token, captured):
        """Replay an optional mapped upload and verify the live read against the resulting store."""
        c = self.ctx
        key = c.bindings.get(target)
        data = c.buffer_data.get(key)
        mode = os.getenv("MTK_GLES_BUFFER_UPLOAD")
        read_write = mode in READ_WRITE_MODES
        partial = mode in ("map_write_partial", "map_read_write_partial")
        map_write = mode in MAPPED_UPLOAD_MODES
        writing = map_write and access == (3 if read_write else 2)
        require(target in HOST_MAP_TARGETS and key and token and c.pack_read is None
                and data is not None and offset + length <= len(data) == c.buffer_sizes.get(key),
                "invalid buffer read mapping")
        if read_write:
            # Require exactly one full read on each side of the modification.
            if self.buffer_upload is None:
                require(self.buffer_initial is not None and self.buffer_initial[:2] == (target, key)
                        and self.buffer_initial[2] is data and len(self.ssbo) == int(writing),
                        "missing initial read or unexpected read/write mapping")
            else:
                require(not writing and len(self.ssbo) == 1, "unexpected final buffer mapping")
            require(writing or (offset, length) == (0, len(data)), "expected a full buffer read")
        else:
            require(not self.ssbo, "duplicate buffer read mapping")
        if writing:
            expected = (17, 501) if partial else (0, len(data))
            require(self.buffer_upload is None and (read_write or not captured) and (offset, length) == expected,
                    "invalid buffer write mapping")
            if partial:
                require(self.buffer_initial is not None and self.buffer_initial[:2] == (target, key)
                        and self.buffer_initial[2] is data, "missing initial buffer contents")
        else:
            require(access == 1 and len(captured) in (0, length), "invalid buffer read mapping")
            if partial:
                require((offset, length) == (0, len(data)), "partial upload requires a full read")
            if map_write and (not read_write or self.buffer_upload is not None):
                require(self.buffer_upload is not None, "missing buffer write mapping")
                upload_target, upload_key, store, payload = self.buffer_upload
                require(target == upload_target and key == upload_key and data is store and data == payload,
                        "mapped buffer upload changed")
        if read_write and writing:
            actual = self.read_write_buffer(target, offset, length, token, captured)
        else:
            actual = self.replay_map_pair(target, offset, length, access, check_unmap=map_write)
        if writing:
            # A partial write replaces only the mapped interval. Keep an immutable
            # expectation, including both untouched ends, independent of later GL calls.
            expected = data[:offset] + actual + data[offset + length:] if partial else actual
            if not read_write:
                self.patch_buffer(target, offset, actual)
            self.buffer_upload = (target, key, c.buffer_data[key], expected)
            return
        require(actual == data[offset:offset + length] and (not captured or captured == actual),
                "mapped buffer read differs")
        self.ssbo.append(actual)
        self.mixed = True

    def failed_map(self, target, offset, length, access):
        # A failed map returns NULL, so the next packet follows the pointer
        # immediately. There is no array length or readable output.
        s, c = self.s, self.ctx
        key = c.bindings.get(target)
        capacity = c.buffer_sizes.get(key, 0)
        expected, token = s.get("IQ")
        require(target == 0x8892 and capacity and not token
                and -1 <= offset <= 128 << 20 and -1 <= length <= 16 << 20
                and access in (1, 2, 4, 5, 9, 0x11, 0x21, 0x1001, 0x1002),
                "unsupported failed buffer map")
        if offset < 0 or length < 0 or offset + length > capacity or access & 0x1000:
            reason = 0x501
        else:
            require(c.mapped or not length or access not in (1, 2), "unexpected map failure")
            reason = 0x502
        require(expected == reason, "unexpected map error")
        if c.mapped:
            # Write mappings normally defer their upload to the unmap packet.
            # Recreate the live mapping only while probing the nested map.
            t, base, size, flags = c.mapped
            require(t == target and flags == 2 and base + size <= capacity,
                    "unsupported nested mapping")
            require(c.fn("glMapBufferRange", "uqqu", P)(*c.mapped), "nested remap failed")
        try:
            self.buffer_probe_error("glMapBufferRange", "uqqu", (target, offset, length, access),
                                    expected, P)
        finally:
            if c.mapped:
                require(c.fn("glUnmapBuffer", "u", B)(target), "nested unmap failed")

    def explicit_buffer_map(self, target, offset, length, token, captured):
        """Replay contiguous successful flushes, leaving rejected probes to failed_flush."""
        s, c = self.s, self.ctx
        check = struct.pack("<I", 0x0200003C)
        marker = struct.pack("<I", 0x02020001)
        pos = s.pos + (16 if s.data[s.pos:s.pos + 4] == check else 0)
        if s.data[pos:pos + 4] != marker:
            return False

        bindings = {0x8892: 0x8894, 0x8893: 0x8895, 0x8F36: 0x8F36, 0x8F37: 0x8F37,
                    0x88EB: 0x88ED, 0x88EC: 0x88EF, 0x8C8E: 0x8C8F, 0x8A11: 0x8A28}
        key = c.bindings.get(target)
        data = c.buffer_data.get(key)
        require(target in bindings and key and token and not captured and data is not None
                and offset + length <= len(data) == c.buffer_sizes.get(key)
                and c.buffers.get(key) and c.binding(bindings[target]) == c.buffers[key],
                "invalid explicit flush mapping")

        # Each inline write precedes its matching flush call. Validate the
        # complete sequence before changing the device or the cached store.
        ranges = []
        while True:
            if s.data[s.pos:s.pos + 4] == check:
                require(s.get("IQI") == (0x0200003C, 0, 0), "recorded explicit flush error")
            if s.data[s.pos:s.pos + 4] != marker:
                break
            s.tag(0x02020001)
            name, start, size = s.get("IqQ")
            require(name == key and 0 <= start and 0 < size <= length - start,
                    "invalid explicit flush range")
            payload = s.take((size + 3) & ~3)[:size]
            require(s.get("IIqqQ") == (0x020000AB, target, start, size, 0),
                    "explicit flush call mismatch")
            ranges.append((start, payload))
        require(s.get() in (0x02000311, 0x020000EE) and s.get("IQQI") == (target, 0, 0, 1),
                "invalid explicit flush unmap")
        ptr = c.fn("glMapBufferRange", "uqqu", P)(target, offset, length, 0x12)
        require(ptr, "explicit flush map failed")
        try:
            for start, payload in ranges:
                C.memmove(ptr + start, payload, len(payload))
                c.fn("glFlushMappedBufferRange", "uqq")(target, start, len(payload))
                c.check()
        finally:
            require(c.fn("glUnmapBuffer", "u", B)(target), "explicit flush unmap failed")
        for start, payload in ranges:
            self.patch_buffer(target, offset + start, payload)
        return True

    def failed_flush(self):
        # A failed flush has no committed bytes. Validate it against a live
        # mapping and never treat a signed error argument as an upload size.
        s, c = self.s, self.ctx
        target, start, size, errors = s.get("IqqQ")
        require(errors == 1 and target in (0xFFFFFFFF, 0x8892)
                and -1 <= start <= 128 << 20 and -1 <= size <= 128 << 20,
                "unsupported mapped flush")
        expected = s.get()
        key = c.bindings.get(target)
        mapped = key and c.mapped and c.mapped[0] == target
        if target == 0xFFFFFFFF:
            reason = 0x500
        elif not mapped or not c.mapped[3] & 0x10:
            reason = 0x502
        else:
            require(start < 0 or size < 0 or start + size > c.mapped[2], "in-range flush")
            reason = 0x501
        require(reason == expected, "unexpected flush error")
        if mapped:
            require(c.mapped[3] in (2, 0x12) and c.mapped[1] + c.mapped[2] <= c.buffer_sizes.get(key, 0),
                    "invalid active flush mapping")
            require(c.fn("glMapBufferRange", "uqqu", P)(*c.mapped), "flush remap failed")
        try:
            self.buffer_probe_error("glFlushMappedBufferRange", "uqq", (target, start, size), reason)
        finally:
            if mapped:
                require(c.fn("glUnmapBuffer", "u", B)(target), "flush unmap failed")

    def copy_buffer(self, mapped=None):
        s, c = self.s, self.ctx
        args = s.get("IIqqq")
        src, dst, start, offset, size = args
        # The two ES 3.0 operands name independent binding points, not
        # necessarily COPY_READ_BUFFER and COPY_WRITE_BUFFER.
        targets = (0x8892, 0x8893, 0x8F36, 0x8F37, 0x88EB, 0x88EC, 0x8C8E, 0x8A11)
        require(src in targets and dst in targets and
                all(-128 << 20 <= n <= 128 << 20 for n in args[2:]), "invalid copy parameters")
        a, b = c.bindings.get(src), c.bindings.get(dst)
        errors = s.get("Q")
        expected = 0
        if not a or not b or (mapped is not None and c.bindings.get(mapped) in (a, b)):
            expected = 0x502
        else:
            require(a in c.buffer_sizes and b in c.buffer_sizes, "unknown copy capacity")
            if (min(start, offset, size) < 0 or start + size > c.buffer_sizes[a]
                    or offset + size > c.buffer_sizes[b]
                    or (a == b and abs(start - offset) < size)):
                expected = 0x501
        if expected:
            require(errors == 1 and s.get() == expected, "wrong copy error")
            self.buffer_probe_error("glCopyBufferSubData", "uuqqq", args, expected)
            return
        require(not errors and not c.mapped, "unexpected copy failure or mapping")
        # Keep tracked vertex/index bytes and cached bounds coherent.
        source = c.buffer_data.get(a)
        if b in c.buffer_data:
            require(source is not None and start + size <= len(source), "unknown copy source")
        c.fn("glCopyBufferSubData", "uuqqq")(*args)
        c.check()
        if b in c.buffer_data:
            self.patch_buffer(dst, offset, source[start:start + size])
        else:
            c.index_bounds.pop(b, None)

    def invalidate_framebuffer(self, op):
        s, c = self.s, self.ctx
        target, count, token = s.get("IiQ")
        # The negative count probe passes NULL, so there is no length field.
        require(count >= 0 or (count == -1 and not token), "invalid attachment count")
        raw = s.blob(4, 256) if token else b""
        require(len(raw) == max(0, count) * 4, "attachment count")
        rect = s.get("4i") if op == 0xC9 else ()
        args = (target, count, C.create_string_buffer(raw) if raw else None, *rect)
        if rect:
            name, fmt = "glInvalidateSubFramebuffer", "uipiiii"
        else:
            name, fmt = "glInvalidateFramebuffer", "uip"
        errors = s.get("Q")
        require(errors <= 1, "multiple invalidate errors")
        expected = s.get() if errors else 0
        if count < 0 or any(x < 0 for x in rect[2:]):
            require(expected == 0x501, "unexpected framebuffer invalidation count or extent error")
        elif errors:
            require(expected in (0x500, 0x502), "unexpected framebuffer invalidation error")
        if expected:
            self.buffer_probe_error(name, fmt, args, expected)
        else:
            c.fn(name, fmt)(*args)

    def clear_buffer(self, op, name, fmt, args, errors):
        if not errors:
            self.ctx.fn(name, fmt)(*args)
            return
        target, slot = args[:2]
        valid = {0x96: (0x84F9,), 0x97: (0x1800, 0x1801),
                 0x98: (0x1800, 0x1802), 0x99: (0x1800,)}[op]
        if target not in valid:
            expected = 0x500
        else:
            limit = self.ctx.binding(0x8824) if target == 0x1800 else 1
            require(slot < 0 or slot >= limit, "unexpected clear failure")
            expected = 0x501
        require(errors == 1 and self.s.get() == expected, "wrong clear error")
        self.buffer_probe_error(name, fmt, args, expected)

    def buffer_probe_error(self, name, fmt, args, expected, result=None):
        s, c = self.s, self.ctx
        if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
            require(s.data[s.pos + 4:s.pos + 16] == struct.pack("<QI", 0, expected),
                    "inconsistent buffer probe error")
        c.check()
        value = c.fn(name, fmt, result)(*args)
        require(c.fn("glGetError", "", U)() == expected, f"{name} error mismatch")
        require(result is None or not value, f"{name} returned success")

    def buffers(self, op):
        s, c = self.s, self.ctx
        if op in (49, 28, 50, 29, 52, 33, 51, 31, 0x9F, 0xA0, 0xAD, 0xAE, 0xA2, 0xAF,
                  0xFB, 0x101):
            if op in (49, 28):
                objects, kind = c.buffers, "Buffers"
            elif op in (0x9F, 0xAD):
                objects, kind = c.queries, "Queries"
            elif op in (0xA2, 0xAF):
                objects, kind = c.feedback_objects, "TransformFeedbacks"
            elif op in (0xA0, 0xAE):
                objects, kind = c.samplers, "Samplers"
            elif op in (0xFB, 0x101):
                objects, kind = c.pipelines, "ProgramPipelines"
            elif op in (50, 29):
                objects, kind = c.fbos, "Framebuffers"
            elif op in (51, 31):
                objects, kind = c.rbos, "Renderbuffers"
            else:
                objects, kind = c.textures, "Textures"
            generate = op in (49, 50, 51, 52, 0xAD, 0xAE, 0xAF, 0x101)
            n, p = s.get("IQ")
            if op in (0xAD, 0x9F, 0xAE, 0xA0, 0xAF, 0xA2) and n == 0xFFFFFFFF:
                require(bool(p) == generate and s.get("Q") == 1, "invalid negative object count")
                name = ("glGen" if generate else "glDelete") + kind
                self.probe_error_query(name, "ip", (-1, C.byref(U()) if generate else None), 0x501)
                return
            if op in (28, 49, 29, 50, 31, 51, 33, 52) and n == 0xFFFFFFFF and not p:
                require(s.get("QI") == (1, 0x501), "invalid negative buffer count error")
                name = ("glGen" if generate else "glDelete") + kind
                self.buffer_probe_error(name, "ip", (-1, None), 0x501)
                return
            require(p and 0 < n <= 64, "buffer count")
            if generate:
                require(not s.get("Q"), f"recorded glGen{kind} error")
            names = s.blob(4, 256)
            require(len(names) == 4 * n, "buffer names")
            ids = struct.unpack("<" + "I" * n, names)
            if generate:
                if op == 0x101:
                    require(len(set(ids)) == n and all(i and i not in objects for i in ids),
                            "invalid generated pipeline names")
                values = (U * n)()
                c.fn("glGen" + kind, "ip")(n, values)
                objects.update(zip(ids, values, strict=True))
                if op == 0xAF:
                    for key in ids:
                        getattr(c, "deleted_feedback", {}).pop(key, None)
            elif op == 0xA2:
                # Failed deletion of active transform feedback preserves the
                # object, its binding and the indexed buffer slots.
                values = (U * n)(*(objects.get(i, 0) for i in ids))
                errors = s.get("Q")
                if errors:
                    require(
                        errors == 1 and s.get() == 0x502 and n in (1, 2) and all(values)
                        and len(set(values)) == n,
                        "invalid transform feedback deletion error",
                    )
                    if n == 2 or s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
                        require(
                            s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                            "inconsistent transform feedback deletion error",
                        )
                    require(
                        c.binding(0x8E25) == values[0] and c.binding(0x8E24) == 1,
                        "expected bound active transform feedback",
                    )
                c.check()
                c.fn("glDeleteTransformFeedbacks", "ip")(n, values)
                require(
                    c.fn("glGetError", "", U)() == (0x502 if errors else 0),
                    "glDeleteTransformFeedbacks error mismatch",
                )
                if errors:
                    require(
                        c.binding(0x8E25) == values[0] and c.binding(0x8E24) == 1,
                        "active transform feedback changed after failed deletion",
                    )
                    return
                c.deleted_feedback = dict(zip(ids, values, strict=True))
                for key in ids:
                    objects.pop(key, None)
                c.feedback_slots = {
                    slot: pair
                    for slot, pair in c.feedback_slots.items()
                    if slot[0] not in values or not slot[0]
                }
            else:
                require(not s.get("Q"), f"recorded glDelete{kind} error")
                values = (U * n)(*(objects.pop(i, 0) for i in ids))
                c.fn("glDelete" + kind, "ip")(n, values)
                if kind == "ProgramPipelines":
                    for key in ids:
                        c.active_programs.pop(key, None)
                        if c.bound_pipeline == key:
                            c.bound_pipeline = 0
                if kind == "Queries":
                    for key in ids:
                        c.query_targets.pop(key, None)
                if kind == "Textures":
                    for live in values:
                        c.levels_2d.pop(live, None)
                if kind == "Framebuffers":
                    for live in values:
                        c.attachments_2d.pop(live, None)
                if kind == "Buffers":
                    # Deletion detaches the current VAO only. Other VAOs keep
                    # the original GL object even if its name is later reused.
                    deleted = {key: live for key, live in zip(ids, values) if live}
                    for vao, (_, _, _, element) in c.vertex_state.items():
                        if vao != c.vao and element in deleted:
                            c.retained_elements.setdefault(vao, deleted[element])
                    for target, value in list(c.bindings.items()):
                        if value in deleted and not (target == 0x8893 and c.vao in c.retained_elements):
                            c.bindings[target] = 0
                    for key in ids:
                        c.buffer_data.pop(key, None)
                        c.buffer_sizes.pop(key, None)
                        c.index_bounds.pop(key, None)
        elif op in (3, 0x90, 0x91):
            target = s.get()
            slot = s.get() if op != 3 else None
            ident = s.get()
            if op == 0x91:
                offset, size = s.get("qq")
            errors = s.get("Q")
            if errors and op in (0x90, 0x91):
                require(errors == 1 and ident and ident in c.buffers, "invalid indexed buffer probe")
                expected = s.get()
                args = (target, slot, c.buffers[ident])
                # Validate against live limits and alignments before dispatch.
                # A failed bind must leave generic and indexed bindings intact.
                limits = {0x8A11: 0x8A2F, 0x8C8E: 0x8C8B, 0x92C0: 0x92DC, 0x90D2: 0x90DD}
                invalid_target = target in (0x8892, 0xFFFFFFFF)
                invalid_value = target in limits and slot >= c.binding(limits[target])
                if op == 0x91:
                    require(-1 <= offset <= 128 << 20 and -1 <= size <= 128 << 20,
                            "invalid buffer range probe")
                    if target in limits:
                        alignment = {0x8A11: 0x8A34, 0x90D2: 0x90DF}.get(target)
                        multiple = c.binding(alignment) if alignment else 4
                        require(multiple, "invalid buffer alignment")
                        invalid_value |= (size <= 0 or offset < 0 or offset % multiple != 0
                                          or (target == 0x8C8E and size % 4 != 0))
                    args += (offset, size)
                require((invalid_target and expected == 0x500) or (invalid_value and expected == 0x501),
                        "unexpected indexed buffer probe error")
                if op == 0x91:
                    self.buffer_probe_error("glBindBufferRange", "uuuqq", args, expected)
                else:
                    self.buffer_probe_error("glBindBufferBase", "uuu", args, expected)
                return
            if errors:
                require(errors == 1 and op == 3 and target == 0xFFFFFFFF and not ident and
                        s.get() == 0x500, "recorded GLES buffer binding error")
                self.buffer_probe_error("glBindBuffer", "uu", (target, 0), 0x500)
                return
            if op == 0x91:
                require(target in (0x90D2, 0x92C0, 0x8A11, 0x8C8E)
                        and (not ident or ident in c.buffers) and offset >= 0 and 0 <= size <= 128 << 20,
                        "unknown buffer range")
            if ident and ident not in c.buffers:
                # ES 2 and ES 3 allow creating array buffers on first bind.
                # Keep the captured name out of the driver's live namespace.
                require(slot is None and target in (0x8892, 0x8893),
                        "unbound GLES buffer")
                live = U()
                c.fn("glGenBuffers", "ip")(1, C.byref(live))
                require(live.value, "implicit buffer allocation failed")
                c.buffers[ident] = live.value
            obj = c.buffers.get(ident, 0)
            require(
                not obj
                or target
                in (
                    0x90D2,
                    0x92C0,
                    0x8A11,
                    0x90EE,
                    0x8892,
                    0x8893,
                    0x8F3F,
                    0x88EB,
                    0x88EC,
                    0x8C8E,
                    0x8C2A,
                    0x8F36,
                    0x8F37,
                ),
                "unsupported GL buffer target",
            )
            c.bindings[target] = ident
            if slot is None:
                c.fn("glBindBuffer", "uu")(target, obj)
                if target == 0x8893:
                    c.retained_elements.pop(c.vao, None)
            else:
                if op == 0x91:
                    c.fn("glBindBufferRange", "uuuqq")(target, slot, obj, offset, size)
                else:
                    c.fn("glBindBufferBase", "uuu")(target, slot, obj)
                if target == 0x8C8E:
                    c.feedback_slots[c.binding(0x8E25), slot] = (ident, obj)
        elif op in (12, 13):
            target = s.get()
            offset = s.get("q") if op == 13 else 0
            size, token = s.get("qQ")
            data = s.blob(limit=128 << 20) if token else None
            usage = s.get() if op == 12 else None
            errors = s.get("Q")
            key = c.bindings.get(target)
            if (os.getenv("MTK_GLES_BUFFER_READ") == "1"
                    and os.getenv("MTK_GLES_BUFFER_UPLOAD") in ("map_write_partial", *READ_WRITE_MODES)):
                require(op == 12 and not errors and key and self.buffer_initial is None
                        and data is not None and len(data) == size == 1019 and usage == 0x88E4,
                        "invalid initial buffer contents")
                self.buffer_initial = (target, key, data)
            if errors:
                # The invalid-parameter probes carry a null data pointer.
                # Validate the failure condition before issuing any GL call.
                require(errors == 1 and not token, "invalid buffer error payload")
                expected = s.get()
                remap = False
                if op == 12:
                    valid = (
                        (target == 0xFFFFFFFF and size == 0 and usage == 0x88E0 and expected == 0x500)
                        or (target == 0x8892 and key and size == 0 and usage == 0xFFFFFFFF and expected == 0x500)
                        or (target == 0x8892 and key and size == -1 and usage == 0x88E0 and expected == 0x501)
                        or (target == 0x8892 and not key and size == 0 and usage == 0x88E0 and expected == 0x502)
                    )
                else:
                    capacity = c.buffer_sizes.get(key)
                    require(-1 <= offset <= 128 << 20 and -1 <= size <= 128 << 20,
                            "invalid buffer error range")
                    remap = (
                        expected == 0x502 and target == 0x8892 and key and capacity is not None
                        and c.mapped and c.mapped[0] == target and c.mapped[3] == 1
                        and c.mapped[1] + c.mapped[2] <= capacity
                    )
                    valid = (
                        (target == 0xFFFFFFFF and expected == 0x500)
                        or (target == 0x8892 and not key and expected == 0x502)
                        or (target == 0x8892 and key and capacity is not None and expected == 0x501
                            and (offset < 0 or size < 0 or offset + size > capacity))
                        or (remap and 0 <= offset and 0 < size and offset + size <= capacity)
                    )
                require(valid, "unexpected buffer error")
                if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
                    require(s.data[s.pos + 4:s.pos + 16] == struct.pack("<QI", 0, expected),
                            "inconsistent buffer error")
                    # The recorder probes the mapping before glBufferData. On
                    # an invalid target or missing binding, the log includes
                    # both errors. The app discards the first and reads the second.
                    after_error = s.pos + 16
                    if (op == 12 and (target == 0xFFFFFFFF or not key)
                            and s.data[after_error:after_error + 8] == struct.pack("<II", 0x0200003F, 0x9145)):
                        query = packet_layout("IQQQI")
                        require(after_error + 4 + query.size <= len(s.data), "truncated debug queue query")
                        _, out, err, length, count = query.unpack_from(s.data, after_error + 4)
                        require(out and not err and length == 1, "invalid debug queue query")
                        if count == 2:
                            c.check()
                            c.fn("glGetBufferParameteriv", "uup")(target, 0x88BC, C.byref(I()))
                            require(c.fn("glGetError", "", U)() == expected, "buffer query error mismatch")
                c.check()
                # Read maps have already been copied and unmapped. Recreate
                # the live mapping for the illegal update, without re-counting it.
                if remap:
                    require(c.fn("glMapBufferRange", "uqqu", P)(*c.mapped), "buffer remap failed")
                try:
                    if op == 12:
                        c.fn("glBufferData", "uqpu")(target, size, None, usage)
                    else:
                        c.fn("glBufferSubData", "uqqp")(target, offset, size, None)
                    require(c.fn("glGetError", "", U)() == expected, "buffer error mismatch")
                finally:
                    if remap:
                        require(c.fn("glUnmapBuffer", "u", B)(target), "buffer unmap failed")
                return
            if op == 13:
                require(token and key and 0 <= offset and offset + size <= c.buffer_sizes.get(key, 0),
                        "buffer subrange")
                require(len(data) == size, "subrange length")
                c.fn("glBufferSubData", "uqqp")(target, offset, size, data)
                self.patch_buffer(target, offset, data)
                return
            require(
                target
                in (
                    0x90D2,
                    0x92C0,
                    0x8A11,
                    0x90EE,
                    0x8892,
                    0x8893,
                    0x8F3F,
                    0x88EB,
                    0x88EC,
                    0x8C8E,
                    0x8C2A,
                    0x8F36,
                    0x8F37,
                )
                and 0 < size <= 128 << 20,
                "storage buffer allocation",
            )
            require(data is None or len(data) == size, "buffer upload size")
            # A GPU-written storage buffer can also supply vertex attributes
            # and indirect draw parameters without any host copy.
            require(key, "buffer allocation without binding")
            c.buffer_sizes[key] = size
            # An element buffer can be reallocated via a copy target. Cached
            # index bounds belong to the allocation, not the binding target.
            c.index_bounds.pop(key, None)
            # A store allocated through a pixel, uniform or texture buffer
            # binding can be rebound for vertex/index uploads.
            if target in (0x8892, 0x8893, 0x8F3F, 0x8F36, 0x8F37, 0x8C8E,
                          0x88EB, 0x88EC, 0x8A11, 0x8C2A):
                c.buffer_data[key] = data if data else bytearray(size)
            else:
                c.buffer_data.pop(key, None)
            c.fn("glBufferData", "uqpu")(target, size, data, usage)
        elif op == 0xCF:
            target, offset, length, access, errors = s.get("IqqIQ")
            if errors:
                require(os.getenv("MTK_GLES_BUFFER_READ") != "1"
                        or os.getenv("MTK_GLES_BUFFER_UPLOAD") not in MAPPED_UPLOAD_MODES,
                        "recorded buffer map failed")
                require(errors == 1, "invalid map error count")
                self.failed_map(target, offset, length, access)
                return
            require(
                target
                in (
                    0x90D2,
                    0x92C0,
                    0x8A11,
                    0x90EE,
                    0x88EB,
                    0x8892,
                    0x8893,
                    0x88EC,
                    0x8C8E,
                    0x8C2A,
                    0x8F36,
                    0x8F37,
                )
                and 0 <= offset and offset + length <= 128 << 20
                and 0 < length <= 16 << 20
                and (access == 1 or access & 3 == 2 or (access == 3 and (target == 0x8C2A or target in HOST_MAP_TARGETS)))
                and not c.mapped,
                "unsupported storage map",
            )
            _token = s.get("Q")
            # The recorder may have embedded a copy of the read mapping.
            # Consume its extent only. Return bytes from the replay device.
            captured = s.blob()
            if target == 0x8C2A:
                return self.texture_buffer_map(offset, length, access, _token, captured)
            if os.getenv("MTK_GLES_BUFFER_READ") == "1":
                return self.read_uploaded_buffer(target, offset, length, access, _token, captured)
            if access == 3:
                self.read_write_buffer(target, offset, length, _token, captured)
                return
            if self.mapped_queries(
                target, offset, length, access, errors, _token, captured
            ):
                return
            if access == 0x12 and self.explicit_buffer_map(target, offset, length, _token, captured):
                return
            if target in (0x8F36, 0x8F37):
                key = c.bindings.get(target)
                if access in (2, 0x6, 0xA, 0x22):
                    # COPY_READ and COPY_WRITE both accept mapped uploads. The
                    # same store may then be bound as a vertex or index buffer.
                    data = c.buffer_data.get(key)
                    require(key and _token and not captured and data is not None
                            and offset + length <= len(data) == c.buffer_sizes.get(key),
                            "invalid copy write mapping")
                    upload = self.replay_map_pair(target, offset, length, access, check_unmap=True)
                    self.patch_buffer(target, offset, upload)
                    return
                require(key and _token and not errors and (offset, length, access) == (0, 4, 1)
                        and len(captured) in (0, length) and length <= c.buffer_sizes.get(key, 0),
                        "unsupported copy read mapping")
                ptr = c.fn("glMapBufferRange", "uqqu", P)(target, offset, length, access)
                require(ptr, "copy map failed")
                try:
                    data = C.string_at(ptr, length)
                    require(not captured or data == captured, "copy control bytes differ")
                    if path := os.getenv("MTK_GLES_DEBUG_MAP"):
                        with Path(path).open("ab") as trace:
                            trace.write(data)
                    s.tag(0x0200009D)
                    self.copy_buffer(mapped=target)
                    if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
                        require(s.get("IQI") == (0x0200003C, 0, 0x502), "unexpected mapped copy error")
                        # In log mode the application reads the single error while
                        # the source or destination is still mapped. Decode these
                        # inside the map packet, without re-entering trim indexing.
                        if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003F):
                            for pname in (0x9145, 0x8243):  # message count, next length
                                s.tag(0x0200003F)
                                require(s.data[s.pos:s.pos + 4] == struct.pack("<I", pname),
                                        "unexpected mapped copy debug query")
                                Player.gl(self, 63)
                            s.tag(0x02000240)
                            require(s.data[s.pos:s.pos + 8] == struct.pack("<II", 1, c.binding(0x8243))
                                    and c.binding(0x9145) == 1, "invalid mapped copy debug read")
                            Player.gl(self, 0x240)
                    require(s.get() in (0x02000311, 0x020000EE) and s.get() == target
                            and not s.blob(limit=0) and s.get("QI") == (0, 1), "invalid copy unmap")
                finally:
                    require(c.fn("glUnmapBuffer", "u", B)(target), "copy unmap failed")
                return
            if target == 0x88EB and access == 1:
                pending = c.pack_read
                require(
                    pending is not None
                    and pending.data is None
                    and not errors
                    and c.bindings.get(target) == pending.buffer
                    and offset == 0
                    and pending.packing.extent
                    <= length
                    <= c.buffer_sizes.get(pending.buffer, 0)
                    and length
                    <= pending.packing.start
                    + pending.packing.rows * pending.packing.stride
                    and len(captured) in (0, length),
                    "invalid PBO mapping",
                )
            if target == 0x8C8E:
                key = c.bindings.get(target)
                require(
                    key
                    and not errors
                    and _token
                    and len(captured) in (0, length)
                    and offset + length <= c.buffer_sizes.get(key, 0),
                    "invalid transform feedback mapping",
                )
            c.mapped = (target, offset, length, access)
            if access == 1:
                if target == 0x8C8E:
                    self.feedback_bytes += length
                    require(
                        self.feedback_bytes <= 256 << 20,
                        "transform feedback output too large",
                    )
                elif target != 0x88EB:
                    self.mixed |= target != 0x90D2
                    c.fn("glMemoryBarrier", "u")(0x200)
                ptr = c.fn("glMapBufferRange", "uqqu", P)(
                    target, offset, length, access
                )
                require(ptr, "storage read mapping failed")
                require(
                    sum(map(len, self.ssbo)) + length <= 256 << 20,
                    "storage output exceeds limit",
                )
                if target == 0x88EB:
                    # The dEQP PBO control reads the same image directly next.
                    # Compare the real mapped bytes without adding a duplicate frame.
                    packed = C.string_at(ptr, length)
                    self.patch_buffer(target, offset, packed)
                    pending.data = pending.packing.pixels(packed)
                elif target == 0x8C8E:
                    feedback = C.string_at(ptr, length)
                elif (target == 0x8892 and offset == 0 and length == 5 and
                      (control := os.getenv("MTK_GLES_DEBUG_MAP"))):
                    require(not errors and _token and len(captured) in (0, length),
                            "invalid debug control map")
                    with Path(control).open("ab") as trace:
                        trace.write(C.string_at(ptr, length))
                else:
                    self.ssbo.append(C.string_at(ptr, length))
                require(c.fn("glUnmapBuffer", "u", B)(target), "storage unmap failed")
                if target == 0x8C8E:
                    require(
                        not captured or captured == feedback,
                        "mapped transform feedback differs",
                    )
                    if path := os.getenv("MTK_GLES_TF"):
                        with Path(path).open("ab") as trace:
                            trace.write(struct.pack("<QQ", offset, length) + feedback)
        elif op in (0x311, 0xEE):
            if not c.mapped:
                target = s.get()
                require(target == 0x8892 and c.bindings.get(target) in c.buffer_sizes
                        and s.get("QQII") == (0, 1, 0x502, 0), "missing mapped buffer")
                self.buffer_probe_error("glUnmapBuffer", "u", (target,), 0x502, B)
                return
            target, offset, length, access = c.mapped
            s.tag(target)
            upload = s.blob()
            errors = s.get("Q")
            s.tag(1)
            if target == 0x8C8E:
                require(
                    not errors and (access & 2 or not upload),
                    "invalid transform feedback unmap",
                )
            if target == 0x88EB and access == 1:
                pending = c.pack_read
                require(
                    pending is not None
                    and not errors
                    and not upload
                    and c.bindings.get(target) == pending.buffer,
                    "invalid PBO unmap",
                )
                pending.unmapped = True
                if pending.compared:
                    c.pack_read = None
            if target == 0x8892 and access & 0x10:
                require(not errors and not upload and access & 2, "invalid explicit flush unmap")
            elif access & 2:
                require(len(upload) == length, "storage write extent mismatch")
                c.fn("glBufferSubData", "uqqp")(target, offset, length, upload)
                self.patch_buffer(target, offset, upload)
            c.mapped = None
        elif op == 0xFD:
            offset, errors = s.get("qQ")
            if errors:
                return self.rejected_dispatch((offset,), errors)
            require(
                0 <= offset <= (16 << 20) - 12 and offset % 4 == 0,
                "indirect dispatch offset",
            )
            # glDispatchComputeIndirect leaves group count validation to the caller.
            c.fn("glMemoryBarrier", "u")(0x240)
            ptr = c.fn("glMapBufferRange", "uqqu", P)(0x90EE, offset, 12, 1)
            require(ptr, "invalid indirect dispatch buffer")
            x, y, z = struct.unpack("<3I", C.string_at(ptr, 12))
            require(
                c.fn("glUnmapBuffer", "u", B)(0x90EE), "indirect dispatch unmap failed"
            )
            require(
                max(x, y, z) <= 65535 and x * y * z <= 65536,
                "indirect dispatch dimensions",
            )
            self.dispatched = True
            c.fn("glDispatchComputeIndirect", "q")(offset)
        elif op == 0xFC:
            x, y, z, errors = s.get("IIIQ")
            if errors:
                return self.rejected_dispatch((x, y, z), errors)
            groups = x * y * z
            require(max(x, y, z) <= 65535 and 0 < groups <= 1536 * 1024, "dispatch dimensions")
            # Large indirect meshes generate one vertex or cell per group.
            # Check the linked shader before extending the usual group budget.
            if groups > 512 * 512:
                require(z == 1 and c.bound_program, "dispatch dimensions")
                local = (I * 3)()
                c.fn("glGetProgramiv", "uup")(c.objects[c.bound_program], 0x8267, local)
                require(tuple(local) == (1, 1, 1), "dispatch work group size")
            self.dispatched = True
            c.fn("glDispatchCompute", "uuu")(x, y, z)
        elif op == 70:
            s.take(8)
            out = s.get("Q")
            s.take(8)
            if out:
                s.blob(4)
        elif op in (0x108, 0x10A, 0x10B):
            self.resource_query(op)

    def rejected_dispatch(self, args, errors):
        """Only reproduce known invalid dispatches after proving they cannot run."""
        s, c = self.s, self.ctx
        require(errors == 1 and s.pos + 20 <= len(s.data), "invalid compute dispatch error")
        indirect = len(args) == 1
        if c.bound_program:
            program = c.objects.get(c.bound_program)
            require(program and c.binding(0x8B8D) == program, "compute program binding mismatch")
            local = (I * 3)()
            c.fn("glGetProgramiv", "uup")(program, 0x8267, local)
            require(min(local) > 0, "missing linked compute shader")
        else:
            pipeline = c.pipelines.get(c.bound_pipeline)
            require(pipeline and not c.binding(0x8B8D) and c.binding(0x825A) == pipeline,
                    "compute pipeline binding mismatch")
            stage = I(-1)
            c.fn("glGetProgramPipelineiv", "uup")(pipeline, 0x91B9, C.byref(stage))
            require(not stage.value and args in ((1, 1, 1), (0,)), "expected inactive compute stage")
        if indirect:
            # Check the binding and storage, never map an invalid command.
            offset, = args
            key = c.bindings.get(0x90EE, 0)
            require((not key or c.buffers.get(key)) and c.binding(0x90EF) == c.buffers.get(key, 0),
                    "dispatch buffer binding mismatch")
            if key:
                size = C.c_int64(-1)
                c.fn("glGetBufferParameteri64v", "uup")(0x90EE, 0x8764, C.byref(size))
                require(c.bound_program and size.value == c.buffer_sizes.get(key) == 12 and offset in (1024, 13),
                        "unexpected invalid dispatch buffer range")
            else:
                require(offset in (0, -1), "unexpected unbound dispatch offset")
            expected = 0x501 if offset in (-1, 13) else 0x502
            self.probe_error_query("glDispatchComputeIndirect", "q", args, expected)
        else:
            expected = 0x502
            if c.bound_program:
                require(args.count(1) == 2, "invalid compute group count probe")
                axis = next(i for i in range(3) if args[i] != 1)
                limit = I()
                c.fn("glGetIntegeri_v", "uup")(0x91BE, axis, C.byref(limit))
                require(limit.value > 0 and args[axis] == limit.value + 1, "compute group limit mismatch")
                expected = 0x501
            self.probe_error_query("glDispatchCompute", "uuu", args, expected)

    def resource_query(self, op):
        s, c = self.s, self.ctx
        key, interface = s.get("II")
        require(key in c.objects, "unknown program for resource query")
        program = c.objects[key]
        if op in (0x108, 0x109):
            require(s.get("Q"), "missing resource name")
            name = s.blob(limit=4096)
            require(b"\0" not in name and not s.get("Q"), "invalid resource lookup")
            location = op == 0x109
            fn = "glGetProgramResourceLocation" if location else "glGetProgramResourceIndex"
            expected = s.get("i" if location else "I")
            query = c.fn(fn, "uup", I if location else U)
            actual = query(program, interface, C.create_string_buffer(name))
            require(actual == expected, f"{fn} result differs")
            return

        index = s.get()
        if op == 0x10B:
            count, token = s.get("iQ")
            require(token and 0 < count <= 256, "resource property count")
            properties = s.blob(4, 4 * count)
            require(len(properties) == 4 * count, "resource property array")
        capacity, length, output, errors = s.get("iQQQ")
        require(output and not errors and 0 <= capacity <= 4096, "invalid resource output")
        recorded = s.blob(4, 4) if length else None
        require(not length or len(recorded) == 4, "invalid resource length")
        written = I(-1)
        if op == 0x10A:
            expected = s.blob(limit=4096)
            # A zero-size query writes nothing. PVR may still serialize
            # preexisting contents of the application's output buffer.
            buf = C.create_string_buffer(max(1, capacity))
            C.memset(buf, 0xFF, len(buf))
            c.fn("glGetProgramResourceName", "uuuipp")(
                program, interface, index, capacity, C.byref(written) if length else None, buf)
            if capacity:
                require(len(expected) < capacity and buf.value == expected, "resource name differs")
            else:
                require(buf.raw == b"\xff", "zero-sized resource name changed")
            n = len(expected) if capacity else 0
        else:
            expected = s.blob(4, 4096 * 4)
            require(len(expected) == capacity * 4, "resource parameter extent")
            query = c.fn("glGetProgramResourceiv", "uuuipipp")
            buf = (I * max(1, capacity))()
            # The recorder stores capacity integers even when fewer were
            # returned. Obtain the actual length separately for a null length
            # argument and compare only the initialized prefix.
            args = program, interface, index, count, C.create_string_buffer(properties), capacity
            poison = bytes(b ^ 255 for b in expected)
            C.memmove(buf, poison, len(poison))
            query(*args, C.byref(written), buf)
            n = written.value
            require(0 <= n <= capacity and bytes(buf)[:n * 4] == expected[:n * 4],
                    "resource parameters differ")
            if not length:
                C.memmove(buf, poison, len(poison))
                query(*args, None, buf)
                require(bytes(buf)[:n * 4] == expected[:n * 4], "null-length resource result differs")
        if length:
            require(written.value == n and bytes(written) == recorded, "resource length differs")

    def reset_uniforms(self, key, program):
        # Relinking also invalidates locations and array writes from the old executable.
        c = self.ctx
        c.uniform_writes.pop(program, None)
        c.uniform_arrays.pop(key, None)
        for table in (c.uniform_locations, c.uniform_names, c.array_bindings):
            for entry in [entry for entry in table if entry[0] == key]:
                del table[entry]

    def rejected_uniform(self, errors, loc, name, fmt, args, data, count=1):
        """Check a negative glUniform call without advancing the successful write history."""
        s, c = self.s, self.ctx
        require(errors == 1 and s.get() == 0x502 and
                s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                "inconsistent uniform error query")
        require(count in (1, 2) and not any(data) and not c.bound_pipeline,
                "unexpected rejected uniform payload")
        program, location = c.uniform_target(loc)
        require(c.binding(0x8B8D) == (program or 0), "unexpected current program")
        if loc in (0xFFFFFFFF, 0xFFFFFFFE):
            # -1 is ignored with a current program. Without one it is an error.
            require(count == 1 and location == I(loc).value and
                    (bool(program) == (loc == 0xFFFFFFFE)), "unexpected negative uniform location")
        else:
            key = (c.bound_program, loc)
            uniform = c.uniform_names.get(key)
            require(program and uniform and c.uniform_locations.get(key) == location and location >= 0,
                    "unknown uniform error target")
            index = U(0xFFFFFFFF)
            c.fn("glGetUniformIndices", "uipp")(program, 1, (C.c_char_p * 1)(uniform), C.byref(index))
            require(index.value != 0xFFFFFFFF, "unknown active uniform")
            query = c.fn("glGetActiveUniformsiv", "uipup")
            size, typ = I(), I()
            query(program, 1, C.byref(index), 0x8A38, C.byref(size))
            query(program, 1, C.byref(index), 0x8A37, C.byref(typ))
            # Only non-array vec4, ivec4, uvec4, mat4 and sampler2D probes.
            setters = {0x8B52: ("4f", "4fv"), 0x8B55: ("4i", "4iv"), 0x8DC8: ("4ui", "4uiv"),
                       0x8B5C: ("Matrix4fv",), 0x8B5E: ("1i", "1iv")}
            require(size.value == 1 and typ.value in setters and
                    (count > 1 or name.removeprefix("glUniform") not in setters[typ.value]),
                    "uniform call does not explain recorded error")
        self.buffer_probe_error(name, fmt, (location, *args), 0x502)

    def program_uniform(self, op):
        """glProgramUniform targets its explicit program, independent of glUseProgram."""
        s, c = self.s, self.ctx
        key, loc = s.get("II")
        require(key in c.objects, "unknown uniform program")
        program = c.objects[key]
        location = c.uniform_locations.get((key, loc), I(loc).value)
        if op < 0x129:
            width, variant = divmod(op - 0x111, 6)
            width += 1
            kind = ("f", "i", "ui")[variant // 2]
            name = f"glProgramUniform{width}{kind}"
            if variant % 2 == 0:
                fmt = {"f": "f", "i": "i", "ui": "I"}[kind]
                values = [s.get(fmt) for _ in range(width)]
                require(not s.get("Q"), "recorded program uniform error")
                arg = "u" if kind == "ui" else fmt
                c.fn(name, "ui" + arg * width)(program, location, *values)
                c.remember_uniform(program, location, kind, struct.pack("<" + fmt * width, *values))
                return
            count, token = s.get("IQ")
            require(count <= 4096, "unsupported program uniform count")
            name += "v"
            fmt, args = "uiip", (count,)
        else:
            dim = ("2", "2x3", "2x4", "3", "3x2", "3x4", "4", "4x2", "4x3")[op - 0x129]
            width = int(dim[0]) * int(dim[-1])
            count, transpose, token = s.get("IIQ")
            require(count <= 1024 and transpose in (0, 1), "invalid program matrix parameters")
            kind = "f"
            name = f"glProgramUniformMatrix{dim}fv"
            fmt, args = "uiibp", (count, transpose)
        require(token, "missing program uniform data")
        data = s.blob(4, 65536)
        require(len(data) == 4 * count * width, "program uniform array length")
        require(not s.get("Q"), "recorded program uniform error")
        c.fn(name, fmt)(program, location, *args, C.create_string_buffer(data))

        c.remember_uniform(program, location, kind, data, count,
                           int(dim[0]) if op >= 0x129 and transpose else 0)

    def uniform_array_element(self, key, loc, location, op):
        # Carbon 2026 R2 sometimes records a zero count for u[1] and later.
        # Reconstruct only values justified by a write, a linked zero-initialized
        # array or a verified layout binding. The caller checks every component.
        c = self.ctx
        program = c.objects[key]
        name = c.uniform_names.get((key, loc), b"")
        base, _, suffix = name.rpartition(b"[")
        require(base and suffix.endswith(b"]") and suffix[:-1].isdigit()
                and len(suffix) <= 10, "empty uniform result")
        element = int(suffix[:-1])
        write = c.uniform_writes.get(program, {}).get(location)
        first = base + b"[0]"
        anchor = c.array_bindings.get((key, first))
        if write:
            require(element and write[0] == {0x4B: "f", 0x4C: "i", 0xC5: "ui"}[op],
                    "unverified uniform array element")
        else:
            require(element and anchor and anchor[2] == op,
                    "unverified uniform array element")
        get_location = c.fn("glGetUniformLocation", "up", I)
        start = get_location(program, first)
        require(start >= 0 and start + element == location, "uniform array location mismatch")
        index = U(0xFFFFFFFF)
        names = (C.c_char_p * 1)(first)
        c.fn("glGetUniformIndices", "uipp")(program, 1, names, C.byref(index))
        require(index.value != 0xFFFFFFFF, "unknown uniform array")
        query = c.fn("glGetActiveUniformsiv", "uipup")
        size, typ = I(), I()
        query(program, 1, C.byref(index), 0x8A38, C.byref(size))  # GL_UNIFORM_SIZE
        query(program, 1, C.byref(index), 0x8A37, C.byref(typ))  # GL_UNIFORM_TYPE
        require(element < size.value and typ.value, "uniform array index out of range")
        if not write:
            live_base, recorded_base, _, first_result = anchor
            require(live_base == start and start not in c.uniform_writes.get(program, {}),
                    "unverified uniform array base")
            linked = c.uniform_arrays.get(key, {}).get(base)
            if linked and not any(first_result):
                # The first element's full width and zero bits were verified by
                # glGetUniform*v. Check both recorded and live array locations.
                kind, slots = linked
                require(kind == typ.value and len(slots) == 4 * size.value
                        and struct.unpack_from("<I", slots)[0] == recorded_base
                        and struct.unpack_from("<I", slots, 4 * element)[0] == loc,
                        "uniform array link metadata mismatch")
                return first_result
            # GLSL layout(binding=N) assigns consecutive units to sampler
            # and image array elements without a glProgramUniform write.
            unit = int.from_bytes(first_result, "little", signed=True)
            require(op == 0x4C and len(first_result) == 4 and 0 <= unit < 65536
                    and typ.value in (0x8B5E, 0x8B5F, 0x904D, 0x904E),
                    "unsupported uniform binding array")
            return struct.pack("<i", unit + element)
        kind, data = write
        if 0x8B56 <= typ.value <= 0x8B59:  # GL_BOOL through GL_BOOL_VEC4
            fmt = {"f": "f", "i": "i", "ui": "I"}[kind]
            data = b"".join(struct.pack("<" + fmt, int(v != 0))
                            for v, in struct.iter_unpack("<" + fmt, data))
        return data

    def program_query(self):
        s, c = self.s, self.ctx
        key, pname, out, errors = s.get("IIQQ")
        if errors and (pname == 0x8267 or 0x8E75 <= pname <= 0x8E79):
            # Without a linked compute or tessellation stage Carbon records INVALID_OPERATION
            # and glGetError, omitting the output array. A shader ID would yield
            # the same error for a different reason, so verify the live program.
            require(errors == 1 and out and key in c.objects and
                    c.fn("glIsProgram", "u", B)(c.objects[key]), "invalid shader stage program query")
            value = (I * 3)() if pname == 0x8267 else C.byref(I())
            self.probe_error_query("glGetProgramiv", "uup", (c.objects[key], pname, value), 0x502)
            return
        if pname not in (0x8916, 0x8917, 0x8918, 0x887F):
            require(not errors, "unexpected glGetProgramiv error")
            if out:
                s.blob(4)
            return
        # Geometry queries on an unlinked program or one without a geometry
        # shader return INVALID_OPERATION. PVR omits the entire result array.
        require(out and key in c.objects and errors <= 1, "invalid geometry program query")
        expected = 0
        if errors:
            expected = s.get()
            require(expected == 0x502, "unexpected geometry program query error")
        else:
            require(s.get("Q") == 1, "invalid geometry program query length")
            recorded = s.get("i")
        if s.data[s.pos:s.pos + 4] == struct.pack("<I", 0x0200003C):
            require(s.data[s.pos + 4:s.pos + 16] == struct.pack("<QI", 0, expected),
                    "inconsistent recorded glGetProgramiv error")
        value = I(0 if errors else ~recorded)
        c.fn("glGetProgramiv", "uup")(c.objects[key], pname, C.byref(value))
        require(c.fn("glGetError", "", U)() == expected, "glGetProgramiv error mismatch")
        if not errors:
            require(value.value == recorded, "glGetProgramiv result mismatch")

    def program_binding(self, op):
        """Validate rejected bindings against the local object type and limits."""
        s, c = self.s, self.ctx
        key, index = s.get("II")
        if op == 2:
            require(s.get("Q"), "missing attribute name")
            raw = s.blob(limit=4096)
            fn, fmt, arg = "glBindAttribLocation", "uup", C.create_string_buffer(raw)
        else:
            fn, fmt, arg = "glUniformBlockBinding", "uuu", s.get()
        errors = s.get("Q")
        if not errors:
            require(key in c.objects, "unknown program for binding")
            c.fn(fn, fmt)(c.objects[key], index, arg)
            return

        code = s.get()
        require(errors == 1 and code in (0x501, 0x502) and
                s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, code),
                "inconsistent program binding error")
        unknown = key == 0xFFFFFFFF and key not in c.objects
        if unknown:
            obj = 0xFFFFFFFE
            require(obj not in c.objects.values(), "binding probe name in use")
        else:
            require(key and key in c.objects, "unknown binding probe object")
            obj = c.objects[key]
        program = c.fn("glIsProgram", "u", B)(obj)
        shader = c.fn("glIsShader", "u", B)(obj)
        require(int(bool(program)) + int(bool(shader)) == int(not unknown),
                "unexpected binding probe object type")
        if op == 2:
            limit = c.binding(0x8869)
            if program and index == limit:
                require(raw == b"test", "invalid out-of-range attribute probe")
                expected = 0x501
            else:
                require(index == limit - 1 and raw == (b"gl_test" if program else b"test"),
                        "invalid reserved attribute or object probe")
                expected = 0x501 if unknown else 0x502
        else:
            require(arg == 0, "unexpected uniform block binding point")
            if program:
                # The suite also passes MAX_UNIFORM_BUFFER_BINDINGS as
                # the block index. Check the actual invalid index, not the label.
                query = c.fn("glGetProgramiv", "uup")
                blocks, uniforms = I(-1), I(-1)
                query(obj, 0x8A36, C.byref(blocks))
                query(obj, 0x8B86, C.byref(uniforms))
                require(0 < blocks.value <= index and uniforms.value >= 0 and
                        index in (0xFFFFFFFF, uniforms.value + 1, c.binding(0x8A2F)),
                        "unexpected uniform block index")
            else:
                require(index == 0, "invalid uniform block object probe")
            expected = 0x502 if shader else 0x501
        require(code == expected, "unexpected program binding error")
        self.buffer_probe_error(fn, fmt, (obj, index, arg), expected)

    def rejected_shader_query(self, op):
        s, c = self.s, self.ctx
        # Geometry program queries allow inline errors without glGetError.
        # Keep those with their own parser, including its live status check.
        if op == 0x41 and s.data[s.pos + 4:s.pos + 8] not in (struct.pack("<I", 0x8B82), b"\xff" * 4):
            return False
        scalar = op in (0x41, 0x46)
        offset = s.pos + (16 if scalar else 24)
        if s.data[offset:offset + 8] == bytes(8):
            return False
        key, arg, ptr = s.get("IIQ")
        require(ptr and (scalar or s.get("Q")) and s.get("Q") == 1, "invalid shader query layout")
        live, kind = key, 0
        if op != 0x44:
            if key == 0xFFFFFFFF:
                require(key not in c.objects and key not in c.objects.values(), "shader probe name in use")
            else:
                require(key and key in c.objects, "unknown shader query object")
                live = c.objects[key]
                shader = c.fn("glIsShader", "u", B)(live)
                program = c.fn("glIsProgram", "u", B)(live)
                require(bool(shader) != bool(program), "invalid shader query object type")
                kind = 1 if shader else 2
        expected = shader_state_error(op, key, arg, kind)
        require(expected, "invalid shader query arguments")
        # Use bounded local storage even for failed queries, never the captured addresses.
        if scalar:
            fmt, args = "uup", (live, arg, C.byref(I()))
        elif op == 0x44:
            fmt, args = "uupp", (key, arg, (I * 2)(), C.byref(I()))
        else:
            value = U() if op == 0x38 else C.create_string_buffer(128)
            fmt, args = "uipp", (live, I(arg).value, C.byref(I()), C.byref(value))
        self.probe_error_query(SHADER_STATE_QUERIES[op], fmt, args, expected)
        return True

    def rejected_shader_call(self, op):
        """Replay a recorded failure without publishing an object or a successful state change."""
        s, c = self.s, self.ctx
        if op == 98 and s.data[s.pos + 8:s.pos + 16] != bytes(8):
            return False  # normal glShaderSource has a non-null string array
        size = {1: 8, 37: 8, 97: 40, 98: 24, 0xD2: 12}.get(op, 4)
        if s.data[s.pos + size:s.pos + size + 8] != struct.pack("<Q", 1):
            return False
        offset = s.pos + size + 8
        require(len(s.data) >= offset + 4, "truncated shader error")
        recorded = struct.unpack_from("<I", s.data, offset)[0]
        following = offset + 4 + (4 if op == 26 else 0)
        require(recorded in (0x500, 0x501, 0x502)
                and s.data[following:following + 16] == struct.pack("<IQI", 0x0200003C, 0, recorded),
                "missing or inconsistent shader error query")

        def live(key):
            require(key and key in c.objects, "unknown shader probe name")
            obj = c.objects[key]
            # A deleted name can be reused as a different object type.
            shader = c.fn("glIsShader", "u", B)(obj)
            program = c.fn("glIsProgram", "u", B)(obj)
            require(not (shader and program), "ambiguous shader probe name")
            return obj, "shader" if shader else "program" if program else None

        result = None
        if op == 26:
            stage = s.get()
            require(stage == 0xFFFFFFFF, "invalid rejected shader stage")
            name, fmt, args, expected, result = "glCreateShader", "u", (stage,), 0x500, U
        elif op == 97:
            count, token, n, key, fmt_id, data, length = s.get("iQQIIQi")
            require(count == n == 1 and token and fmt_id == 0xFFFFFFFF and not data and not length,
                    "invalid shader binary probe")
            obj, kind = live(key)
            require(kind == "shader" and not c.binding(0x8DF9), "unexpected shader binary formats")
            name, fmt, args, expected = "glShaderBinary", "ipupi", (1, (U * 1)(obj), fmt_id, None, 0), 0x500
        elif op == 98:
            key, count, strings, lengths = s.get("IiQQ")
            require(count in (-1, 0) and not strings and not lengths, "invalid shader source probe")
            obj, kind = live(key)
            require((kind == "shader") == (count == -1), "unexpected shader source object")
            name, fmt, args = "glShaderSource", "uipp", (obj, count, None, None)
            expected = 0x502 if kind == "program" else 0x501
        elif op in (1, 37):
            program, ptype = live(s.get())
            shader, stype = live(s.get())
            if ptype == "program" and stype == "shader":
                attached = c.program_shaders.get(program, set())
                require(bool(attached) if op == 1 else shader not in attached,
                        "unexpected shader attachment state")
            name = "glAttachShader" if op == 1 else "glDetachShader"
            fmt, args, expected = "uu", (program, shader), 0x501 if not ptype or not stype else 0x502
        elif op == 0xD2:
            key, param, value = s.get("IIi")
            obj, kind = live(key)
            if kind == "program":
                require((param, value) in ((0xFFFFFFFF, 1), (0x8257, 2)), "unexpected program parameter")
                expected = 0x500 if param == 0xFFFFFFFF else 0x501
            else:
                require((param, value) == (0x8257, 1), "invalid program parameter probe")
                expected = 0x502 if kind else 0x501
            name, fmt, args = "glProgramParameteri", "uui", (obj, param, value)
        else:
            obj, kind = live(s.get())
            name = {20: "glCompileShader", 30: "glDeleteProgram", 32: "glDeleteShader",
                    89: "glLinkProgram", 130: "glUseProgram", 131: "glValidateProgram"}[op]
            if kind == ("shader" if op in (20, 32) else "program"):
                require(op in (89, 130) and c.binding(0x8E24) and not c.binding(0x8E23),
                        "unexpected live shader or program")
            fmt, args, expected = "u", (obj,), 0x502 if kind else 0x501
        require(s.get("QI") == (1, expected), "invalid recorded shader error")
        if op == 26:
            require(not s.get(), "failed shader creation returned a name")
        self.buffer_probe_error(name, fmt, args, expected, result)
        return True

    def shader(self, op):
        s, c = self.s, self.ctx

        def object_id(allow_zero=False):
            key = s.get()
            if allow_zero and not key:
                return 0
            require(key in c.objects, "unknown GL shader/program")
            return c.objects[key]

        if op == 0xFA:
            stage, count, ptr, n = s.get("IIQQ")
            require(stage in (0x8B30, 0x8B31, 0x91B9, 0x8DD9, 0x8E88, 0x8E87)
                    and ptr and 0 < count == n <= 64, "invalid separable shader")
            texts = []
            for _ in range(count):
                require(s.get("Q"), "missing separable shader source")
                text = s.blob(limit=1 << 20)
                require(b"\0" not in text, "embedded null in separable shader")
                texts.append(text)
            errors, key = s.get("QI")
            require(key and not errors, "invalid separable program")
            s.tag(2)
            s.tag(0x44C)
            attributes = self.link_interface()
            sources = (C.c_char_p * count)(*texts)
            obj = c.fn("glCreateShaderProgramv", "uip", U)(stage, count, sources)
            require(obj and self.link_matches(obj, attributes), "separable program link mismatch")
            self.reset_uniforms(key, obj)
            c.objects[key] = obj
        elif op in (25, 26):
            if op == 26:
                shader_type = s.get()
                require(
                    shader_type in (0x8B30, 0x8B31, 0x91B9, 0x8DD9, 0x8E88, 0x8E87),
                    "unsupported shader stage",
                )
                obj = c.fn("glCreateShader", "u", U)(shader_type)
                c.shaders_without_bindings.discard(obj)
            else:
                obj = c.fn("glCreateProgram", "", U)()
                c.program_shaders[obj] = set()
            s.take(8)
            key = s.get()
            require(obj and key, "could not create GL object")
            c.objects[key] = obj
        elif op == 98:
            shader = object_id()
            count, pointer, n = s.get("IQQ")
            require(
                pointer and n == count and 0 < count <= 64, "invalid shader sources"
            )
            texts = []
            for _ in range(count):
                require(s.get("Q"), "missing shader source")
                texts.append(s.blob(limit=1 << 20))
            if s.get("Q"):
                sizes = s.blob(4, 256)
                require(len(sizes) == 4 * count, "shader length array")
                for text, (length,) in zip(
                    texts, struct.iter_unpack("<i", sizes), strict=True
                ):
                    require(length < 0 or length == len(text), "shader length mismatch")
            s.take(8)
            sources = (C.c_char_p * count)(*texts)
            sizes = (I * count)(*map(len, texts))
            c.fn("glShaderSource", "uipp")(shader, count, sources, sizes)
            # An implicit sampler array starts entirely at zero, whereas
            # layout(binding=0) starts at zero and advances one unit per slot.
            # Do not infer an implicit binding if any stage could specify one.
            if b"binding" in b"".join(texts):
                c.shaders_without_bindings.discard(shader)
            else:
                c.shaders_without_bindings.add(shader)
        elif op == 20:
            shader = object_id()
            s.take(8)
            # Some CTS preprocessor probes require a failed compilation.
            # Verify that the actual compiler returns the recorded status.
            expected = s.get()
            require(expected in (0, 1), "invalid shader compilation status")
            s.blob()
            c.fn("glCompileShader", "u")(shader)
            status = I()
            c.fn("glGetShaderiv", "uup")(shader, 0x8B81, C.byref(status))
            require(status.value == expected, "GLES shader compilation status mismatch")
        elif op == 0x38:
            program = object_id()
            limit, count_ptr, names_ptr, errors = s.get("IQQQ")
            require(0 <= limit <= 64 and names_ptr and not errors, "attached shader query")
            count = s.get() if count_ptr else None
            names = s.blob(4, 4 * limit)
            expected = [c.objects.get(key) for (key,) in struct.iter_unpack("<I", names)]
            require(count is None or count == len(expected), "attached shader count")
            actual, ids = I(), (U * limit)()
            c.fn("glGetAttachedShaders", "uipp")(program, limit, C.byref(actual), ids)
            require(actual.value == len(expected) and ids[:actual.value] == expected,
                    "attached shader mismatch")
        elif op in (1, 37):
            program, shader = object_id(), object_id()
            c.fn("glAttachShader" if op == 1 else "glDetachShader", "uu")(program, shader)
            stages = c.program_shaders.setdefault(program, set())
            if op == 1:
                stages.add(shader)
            else:
                stages.discard(shader)
            s.take(8)
        elif op == 2:
            self.program_binding(op)
        elif op == 0xD2:  # glProgramParameteri
            program = object_id()
            pname, value, errors = s.get("IiQ")
            # PROGRAM_BINARY_RETRIEVABLE_HINT and PROGRAM_SEPARABLE affect linking.
            require(pname in (0x8257, 0x8258) and value in (0, 1) and not errors,
                    "invalid program parameter")
            c.fn("glProgramParameteri", "uui")(program, pname, value)
        elif op in (0xBB, 0xD1):
            self.program_binary(op)
        elif op == 89:
            key = s.get()
            require(key in c.objects, "unknown GL program")
            program = c.objects[key]
            require(not s.get("Q"), "recorded program link error")
            s.tag(2)
            result = s.get()
            if result == 0x44D:
                self.failed_link(key, program)
                return
            require(result == 0x44C, "unknown program link result")
            arrays = {}
            attributes = self.link_interface(arrays)
            c.program_binary = None
            # A link table describes the resulting slots, not explicit bindings.
            # Injecting a redundant binding changes Mesa's serialized program.
            self.reset_uniforms(key, program)
            c.fn("glLinkProgram", "u")(program)
            if not self.link_matches(program, attributes):
                for slot, name in attributes:
                    c.fn("glBindAttribLocation", "uup")(program, slot, name)
                c.fn("glLinkProgram", "u")(program)
                require(
                    self.link_matches(program, attributes), "program attribute mismatch"
                )
            if arrays:
                stages = c.program_shaders.get(program)
                if not stages or not stages.issubset(c.shaders_without_bindings):
                    arrays = {name: info for name, info in arrays.items()
                              if info[0] not in (0x8B5E, 0x8B5F, 0x8B60, 0x904D, 0x904E)}
                c.uniform_arrays[key] = arrays
        elif op in (30, 32):
            if op == 30:
                c.program_binary = None
            c.fn("glDeleteProgram" if op == 30 else "glDeleteShader", "u")(
                object_id(allow_zero=True)
            )
            s.take(8)
        elif op in DRAW_APIS:
            self.draw(op)
        else:
            raise ValueError(f"unhandled GLES opcode 0x{op:x}")

    def advanced_blend_draw_error(self, mode, kind, token):
        """Validate a rejected zero-count glDrawElements, which still checks blend state."""
        s, c = self.s, self.ctx
        require((mode, kind, token) == (4, 0x1405, 0) and s.get("QQI") == (0, 1, 0x502)
                and s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                "invalid advanced blend draw packet")
        require(not c.vao and not c.enabled and not c.bindings.get(0x8893)
                and not c.binding(0x85B5) and not c.binding(0x8895),
                "unexpected advanced blend vertex state")
        equation = c.binding(0x8009)  # GL_BLEND_EQUATION_RGB
        require(c.bound_program in c.objects and c.binding(0x8B8D) == c.objects[c.bound_program]
                and c.fn("glIsEnabled", "u", B)(0xBE2) and c.binding(0x883D) == equation
                and (0x9294 <= equation <= 0x929C or equation in (0x929E, 0x92A0)
                     or 0x92AD <= equation <= 0x92B0), "expected active advanced blending")
        # A shader qualifier mismatch on the default framebuffer, or a second
        # enabled draw buffer on the test FBO. Let GL verify the rejection.
        buffers = (c.binding(0x8825), c.binding(0x8826))
        require(buffers == ((0x8CE0, 0x8CE1) if c.binding(0x8CA6) else (0x405, 0))
                and c.fn("glCheckFramebufferStatus", "u", U)(0x8CA9) == 0x8CD5,
                "unexpected advanced blend framebuffer")
        self.buffer_probe_error("glDrawElements", "uiup", (mode, 0, kind, None), 0x502)

    def empty_draw_clients(self, op, count):
        """Consume a zero-work draw's optional packed attributes without binding pointers."""
        s, c = self.s, self.ctx
        n = s.get("Q")
        if not n:
            return
        require(n <= 16 and not c.vao, "invalid empty draw client count")
        clients = {i for i in c.enabled if i in c.arrays and not c.arrays[i][4]}
        require(len(clients) == n, "unexpected empty draw client array count")
        for _ in range(n):
            index, skip = s.get("IQ")
            require(index in clients, "empty draw client identity")
            clients.remove(index)
            size = attribute_bytes(*c.arrays[index][:2])
            length = len(s.blob())
            # With no indices PVR 0.17 can encode min=-1, max=0.
            # Recognize this exact empty span without using skip as an offset.
            if (op in (41, 0xA6) and not count and skip == (1 << 64) - size
                    and length == 2 * size):
                continue
            require(skip <= 16 << 20 and skip % size == 0 and length % size == 0,
                    "empty draw client layout")

    def read_indirect_buffer(self, target, offset, size):
        """Read just the live command or element range after the draw barrier."""
        c = self.ctx
        key = c.bindings.get(target)
        require(key and offset + size <= c.buffer_sizes.get(key, 0),
                "invalid indirect draw buffer range")
        ptr = c.fn("glMapBufferRange", "uqqu", P)(target, offset, size, 1)
        require(ptr, "invalid indirect draw mapping")
        try:
            return C.string_at(ptr, size)
        finally:
            require(c.fn("glUnmapBuffer", "u", B)(target), "indirect unmap failed")

    def indirect_draw_error(self, op, mode, kind, offset):
        """Verify a rejected ES 3.1 draw without mapping a rejected command range."""
        s, c = self.s, self.ctx
        indexed = op == 0xFF
        command = c.bindings.get(0x8F3F, 0)
        size = 20 if indexed else 16
        capacity = c.buffer_sizes.get(command, 0)
        require(c.bound_program in c.objects and bool(c.bindings.get(0x8893)) == indexed,
                "missing indirect probe state")
        # A failed draw must not authorize a normal draw with unvalidated
        # vertex or index spans. Recognize just one fault in these commands.
        if mode != 4 or (indexed and kind != 0x1403):
            require((mode, kind) in ((0x123, None), (0x123, 0x1403), (4, 0x123))
                    and c.vao and command and capacity == size and not offset,
                    "unexpected indirect draw enum")
            expected = 0x500
        elif not command:
            require(indexed and c.vao and offset, "missing indirect client command")
            # An ES indirect command requires a bound buffer. Never pass
            # the capture's client pointer to the host driver.
            offset = (U * 5)()
            expected = 0x502
        elif not c.vao:
            require(indexed and capacity == size and not offset, "invalid default VAO probe")
            expected = 0x502
        elif offset % 4:
            require(indexed and offset < 4 and capacity == size + offset, "invalid alignment probe")
            expected = 0x501
        else:
            require(indexed and capacity == size and offset in (4, size, 0x7FFFFFFC, 0xFFFFFFFC)
                    and offset + size > capacity, "unexpected indirect draw range")
            expected = 0x502
        require(s.get("QI") == (1, expected) and
                s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, expected),
                "missing or inconsistent indirect draw error")
        # Check live bindings before treating any integer as a buffer offset.
        require((not command or c.buffers.get(command)) and (not c.vao or c.vaos.get(c.vao)),
                "missing indirect draw binding")
        for key, value in ((0x8F43, c.buffers.get(command, 0)), (0x85B5, c.vaos.get(c.vao, 0))):
            actual = I(-1)
            c.fn("glGetIntegerv", "up")(key, C.byref(actual))
            require(actual.value == value, "indirect draw binding mismatch")
        if command:
            n = C.c_int64(-1)
            c.fn("glGetBufferParameteri64v", "uup")(0x8F3F, 0x8764, C.byref(n))
            require(n.value == capacity, "indirect draw capacity mismatch")
        args = (mode, kind, offset) if indexed else (mode, offset)
        self.buffer_probe_error(DRAW_APIS[op], "uup" if indexed else "up", args, expected)
        self.indirect_errors += 1

    def tessellation_draw_error(self, mode):
        """Check the linked stages for the negative GL_PATCHES / TRIANGLES probes."""
        s, c = self.s, self.ctx
        require(c.bound_program in c.objects, "missing tessellation draw program")
        program = c.objects[c.bound_program]
        require(c.binding(0x8B8D) == program, "unexpected tessellation draw program")
        shaders = c.program_shaders.get(program, set())
        stages = set()
        for shader in shaders:
            stage = I(-1)
            c.fn("glGetShaderiv", "uup")(shader, 0x8B4F, C.byref(stage))  # SHADER_TYPE
            stages.add(stage.value)
        c.check()
        tess = stages & {0x8E88, 0x8E87}  # tessellation control / evaluation
        if mode == 4 and not tess:
            return False  # The geometry input primitive must be checked separately.
        require(stages == {0x8B31, 0x8B30} | tess and len(stages) == len(shaders)
                and (mode == 0xE) != (len(tess) == 2), "expected tessellation primitive mismatch")
        require(s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                "missing or inconsistent glGetError after tessellation draw")
        # A program with only one of the tessellation stages must be separable.
        for pname, expected in ((0x8B82, 1), (0x8258, int(len(tess) == 1))):
            value = I(-1)
            c.fn("glGetProgramiv", "uup")(program, pname, C.byref(value))
            c.check()
            require(value.value == expected, "unexpected tessellation link or separability state")
        return True

    def geometry_draw_error(self, mode):
        """Verify a draw primitive mismatch against the linked program."""
        s, c = self.s, self.ctx
        # Line loops/strips and triangle strips/fans feed the same input
        # primitives as lists. Adjacency inputs form two separate families.
        modes = {0: (0,), 1: (1, 2, 3), 4: (4, 5, 6), 10: (10, 11), 12: (12, 13)}
        require(c.bound_program in c.objects and any(mode in group for group in modes.values()),
                "invalid geometry draw program or mode")
        require(s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, 0x502),
                "missing or inconsistent glGetError after geometry draw")
        primitive = I(-1)
        c.fn("glGetProgramiv", "uup")(
            c.objects[c.bound_program], 0x8917, C.byref(primitive)  # GL_GEOMETRY_INPUT_TYPE
        )
        # The query itself fails if there is no geometry shader. Its error
        # must never be mistaken for the draw's INVALID_OPERATION.
        c.check()
        require(primitive.value in modes and mode not in modes[primitive.value],
                "expected a geometry primitive mismatch")

    def rejected_direct_draw(self, op, mode, count, kind, indices, instances, base, first, lower, upper):
        """Handle direct draw probes before interpreting rejected counts as memory spans."""
        s, c = self.s, self.ctx
        count, instances = I(count).value, I(instances).value
        expected = direct_draw_probe_error(op, mode, count, kind, instances, base, first, lower, upper)
        require(s.get("QQI") == (0, 1, expected) and
                s.data[s.pos:s.pos + 16] == struct.pack("<IQI", 0x0200003C, 0, expected),
                "missing or inconsistent direct draw error")
        require(not c.vao and not c.enabled and not c.bindings.get(0x8893)
                and not c.binding(0x85B5) and not c.binding(0x8895), "unexpected probe vertex state")
        if expected == 0x502:
            self.geometry_draw_error(mode)
        elif expected == 0x506:
            require(c.fn("glCheckFramebufferStatus", "u", U)(0x8CA9) == 0x8CD7,
                    "expected an incomplete draw framebuffer")
        if kind is None:
            fmt, args = "uii", (mode, first, count)
        else:
            # PVR records a one-byte fallback for invalid types. Negative
            # instance counts can carry unused bytes after the first index.
            width = 4 if kind == 0x1405 else 1
            require(indices is not None and len(indices) == max(count, 0) * width
                    and not any(indices[:width]), "unexpected rejected draw indices")
            local = (U * max(count, 1))()
            fmt, args = "uiup", (mode, count, kind, local)
            if op in RANGED_DRAWS:
                fmt, args = "uuuiup", (mode, lower, upper, count, kind, local)
        if op in INSTANCED_DRAWS:
            fmt, args = fmt + "i", (*args, instances)
        if op in BASE_VERTEX_APIS:
            fmt, args = fmt + "i", (*args, base)
        self.buffer_probe_error(DRAW_APIS[op], fmt, args, expected)

    def draw(self, op):
        """Decode input spans before submitting a draw. Only live GL buffers use offsets."""
        s, c = self.s, self.ctx
        mode = s.get()
        # All three families use the same packet layout. The range applies
        # to raw indices, the signed base only to vertex fetches.
        ranged = op in RANGED_DRAWS
        instanced = op in INSTANCED_DRAWS
        base_vertex = op in BASE_VERTEX_APIS
        indexed = base_vertex or op in (41, 0xA6, 0xA7, 0xFF)
        indirect = op in (0xFE, 0xFF)
        first, lower, upper, kind = 0, 0, 1, None
        base = 0
        indices = None
        instances = 1
        if indirect:
            kind = s.get() if indexed else None
            offset = s.get("Q")
            rejected = s.data[s.pos:s.pos + 8] == struct.pack("<Q", 1)
            if os.getenv("MTK_GLES_INDIRECT_PROBE") == "1":
                require(rejected and c.bound_program and not self.indirect_errors,
                        "expected a single rejected indirect draw")
            if rejected and c.bound_program:
                return self.indirect_draw_error(op, mode, kind, offset)
            # Compute shaders may produce the draw parameters. Read the actual
            # GPU command before checking its ranges, not a stale host upload.
            size = 20 if indexed else 16
            require(offset % 4 == 0, "unaligned indirect draw offset")
            # BUFFER_UPDATE and COMMAND, plus ELEMENT_ARRAY for indexed draws.
            c.fn("glMemoryBarrier", "u")(0x242 if indexed else 0x240)
            data = self.read_indirect_buffer(0x8F3F, offset, size)
            if indexed:
                count, instances, first, base, reserved = struct.unpack("<IIIiI", data)
            else:
                count, instances, first, reserved = struct.unpack("<4I", data)
            # Apply the same total vertex and per-divisor fetch limits as
            # direct instanced draws below. Small meshes can have many instances.
            require(not reserved and instances, "unsupported indirect draw parameters")
        elif indexed:
            if ranged:
                lower, upper = s.get("II")
            count, kind, token = s.get("IIQ")
            indices = s.blob() if token else None
        else:
            first, count = s.get("II")
        if instanced:
            instances = s.get()
        if base_vertex:
            base = s.get("i")
        if not indirect and s.data[s.pos:s.pos + 16] == struct.pack("<QQ", 0, 1):
            code = s.data[s.pos + 16:s.pos + 20]
            if op == 41 and not count:
                return self.advanced_blend_draw_error(mode, kind, token)
            # Ordinary geometry and pipeline rejections still validate all input spans below.
            if code != struct.pack("<I", 0x502) or (base_vertex and c.bound_program):
                return self.rejected_direct_draw(op, mode, count, kind, indices, instances,
                                                 base, first, lower, upper)
        if ranged:
            require(lower <= upper, "inverted draw index range")
        if not count or not instances:
            # PVR can still store the full hinted vertex range for a zero
            # count draw between consecutive primitive restart markers.
            if not indirect:
                if indexed and not count:
                    require(not indices, "index payload on empty draw")
                self.empty_draw_clients(op, count)
            require(s.get("Q") == 0, "error on empty draw")
            return
        require(0 < count * instances <= 16000000, "draw count")
        if indexed:
            step = {0x1401: 1, 0x1403: 2, 0x1405: 4}.get(kind)
            require(step, "unsupported index type")
            ebo = c.bindings.get(0x8893)
            if ebo:
                require(not indices, "unexpected index payload")
                origin = first * step if indirect else token
                if indirect:
                    # A shader can write indices as well as commands, even
                    # between draws using the same EBO range.
                    indices = self.read_indirect_buffer(0x8893, origin, count * step)
                else:
                    data = c.buffer_data.get(ebo)
                    require(data and origin + count * step <= len(data), "index buffer range")
                    indices = memoryview(data)[origin : origin + count * step]
                index_arg = origin
            else:
                require(
                    not indirect and indices and len(indices) == count * step,
                    "missing client index array",
                )
                index_arg = C.create_string_buffer(indices)
            restart = (1 << (step * 8)) - 1 if c.restart else -1
            ranges = c.index_bounds.setdefault(ebo, {}) if ebo and not indirect else {}
            key = (origin if ebo else 0, count, step, restart)
            if key not in ranges:
                values = memoryview(indices).cast({1: "B", 2: "H", 4: "I"}[step])
                low, high = min(values), max(values)
                if high == restart:
                    high = max((v for v in values if v != restart), default=-1)
                ranges[key] = low, high
            low, high = ranges[key]
            if ranged:
                require(lower <= low and high <= upper, "indices outside declared draw range")
            first, last = low + base, high + base
            require(0 <= first <= last <= 16000000, "unsupported draw index bounds")
        else:
            last = first + count - 1
        split = c.vao and c.vao in c.split_vaos
        client = set()
        for i in c.enabled:
            if split:
                buffer, start, stride, divisor, element = self.bound_vertex_span(i)
            else:
                require(i in c.arrays, "missing vertex attribute binding")
                components, typ, _, stride, buffer, start = c.arrays[i]
                if not buffer:
                    client.add(i)
                    continue
                element = attribute_bytes(components, typ)
                stride = stride or element
                divisor = c.divisors.get(i)
            highest = (instances - 1) // divisor if divisor else last
            available = c.buffer_sizes.get(buffer, 0)
            require(
                start + highest * stride + element <= available,
                f"vertex buffer bounds (buffer {buffer}, stride {stride}, index {highest}, bytes {available})",
            )
        n = 0 if indirect else s.get("Q")
        require(n == len(client) <= 16, "unexpected client array count")
        arrays = {}
        # A different VBO may have been bound since glVertexAttribPointer.
        # Bind zero only while reconstructing client-memory pointers.
        saved = c.bindings.get(0x8892)
        if n and saved:
            c.fn("glBindBuffer", "uu")(0x8892, 0)
        for _ in range(n):
            index, skip = s.get("IQ")
            require(
                index in client and index not in arrays and skip <= 16 << 20,
                "client array identity",
            )
            src = s.blob()
            components, typ, normal, _, _, _ = c.arrays[index]
            element = attribute_bytes(components, typ)
            # In a 0.17 draw packet both the prefix and payload count
            # packed attribute bytes. The original stride only describes
            # application memory, which may interleave other attributes.
            divisor = c.divisors.get(index, 0)
            lo, hi = (0, (instances - 1) // divisor) if divisor else (first, last)
            require(
                skip % element == 0 and len(src) % element == 0
                and skip <= lo * element
                and (hi + 1) * element <= skip + len(src),
                "client array bounds",
            )
            require(not c.vao, "VAO bound with client pointer")
            arrays[index] = C.create_string_buffer(bytes(skip) + src)
            if normal is None:
                c.fn("glVertexAttribIPointer", "uiuip")(
                    index, components, typ, 0, arrays[index]
                )
            else:
                c.fn("glVertexAttribPointer", "uiubip")(
                    index, components, typ, normal, 0, arrays[index]
                )
        if n and saved:
            c.fn("glBindBuffer", "uu")(0x8892, c.buffers[saved])
        errors = s.get("Q")
        if errors:
            require(errors == 1 and s.get() == 0x502, "unexpected recorded draw error")
            if c.bound_program:
                require(op == 40, "unexpected recorded draw error")
                if not (mode in (4, 0xE) and first == 0 and count == 3
                        and not c.vao and not c.enabled and self.tessellation_draw_error(mode)):
                    self.geometry_draw_error(mode)
            else:
                # A pipeline with mismatched stage interfaces must fail
                # validation and independently raise INVALID_OPERATION.
                require(c.bound_pipeline in c.pipelines, "unexpected recorded draw error")
                status = I(-1)
                c.fn("glGetProgramPipelineiv", "uup")(
                    c.pipelines[c.bound_pipeline], 0x8B83, C.byref(status)
                )
                c.check()
                require(status.value == 0, "expected an invalid pipeline")
        if op == 0xFE:
            c.fn("glDrawArraysIndirect", "up")(mode, offset)
        elif op == 0xFF:
            c.fn("glDrawElementsIndirect", "uup")(mode, kind, offset)
        elif op == 0xA4:
            c.fn("glDrawArraysInstanced", "uiii")(mode, first, count, instances)
        elif op == 0xA6:
            c.fn("glDrawElementsInstanced", "uiupi")(
                mode, count, kind, index_arg, instances
            )
        elif op == 0xA7:
            c.fn("glDrawRangeElements", "uuuiup")(
                mode, lower, upper, count, kind, index_arg
            )
        elif ranged:
            c.fn(DRAW_APIS[op], "uuuiupi")(mode, lower, upper, count, kind, index_arg, base)
        elif instanced:
            c.fn(DRAW_APIS[op], "uiupii")(mode, count, kind, index_arg, instances, base)
        elif base_vertex:
            c.fn(DRAW_APIS[op], "uiupi")(mode, count, kind, index_arg, base)
        elif indexed:
            c.fn("glDrawElements", "uiup")(mode, count, kind, index_arg)
        else:
            c.fn("glDrawArrays", "uii")(mode, first, count)
        if errors:
            require(c.fn("glGetError", "", U)() == 0x502, "draw error mismatch")

    def run(self):
        s = self.s
        try:
            while s.ready():
                start = s.pos
                word = s.get()
                api, op = word >> 24, word & 0xFFFFFF
                try:
                    if api == 1:
                        self.egl(op)
                    elif api == 2:
                        self.gl(op)
                    else:
                        raise ValueError(f"unhandled packet 0x{word:x}")
                except ValueError as exc:
                    raise ValueError(
                        f"GLES offset 0x{start:x}, opcode 0x{word:x}: {exc}"
                    ) from exc
            require(not s.external, "unused external GLES data")
            if os.getenv("MTK_GLES_INDIRECT_PROBE") == "1":
                require(self.indirect_errors == 1 and not (self.swaps or self.readbacks or self.ssbo),
                        "expected a single rejected indirect draw without readback")
            if (os.getenv("MTK_GLES_BUFFER_READ") == "1"
                    and os.getenv("MTK_GLES_BUFFER_UPLOAD") in MAPPED_UPLOAD_MODES):
                reads = 2 if os.getenv("MTK_GLES_BUFFER_UPLOAD") in READ_WRITE_MODES else 1
                require(self.buffer_upload is not None and len(self.ssbo) == reads, "missing buffer write or read")
            require(
                self.ctx.pack_read is None,
                "missing matching PBO control readback or unmap",
            )
            if self.final_swap is not None:
                require(self.swap_count, "last_only requires eglSwapBuffers")
                require(
                    self.swap_count == self.final_swap,
                    f"expected {self.final_swap} EGL swaps, observed {self.swap_count}",
                )
            require(
                not (self.typed_rects and self.swaps),
                "mixed typed readbacks and presentation",
            )
            if self.typed_rects and self.readbacks:
                require(
                    len(self.ssbo) == len(self.typed_rects),
                    "mixed buffer and image outputs",
                )
                require(
                    sum(map(len, self.image_reads)) <= 256 << 20,
                    "image readbacks too large",
                )
                return self.image_reads
            if os.getenv("MTK_GLES_FORMAT_PROBE") == "1":
                require(self.read_format == "mixed" and len(self.readbacks) == 2,
                        "expected paired RGBA and BGRA format reads")
            if self.read_format in (0x80E1, "mixed"):
                return self.readbacks
            return self.swaps or self.readbacks or self.ssbo
        finally:
            self.ctx.close()


def play_with_format(path, frames=1, *, last_only=False):
    """Replay all calls. With last_only, frames must count every EGL swap."""
    require(1 <= frames <= 1000, "invalid GLES frame count")
    player = Player(path, final_swap=frames if last_only else None)
    outputs = player.run()
    if last_only:
        require(outputs is player.swaps, "last_only requires EGL swap output")
    expected = 1 if last_only else frames
    rects = [] if outputs is player.swaps else player.read_rects
    if os.getenv("MTK_GLES_RECTS") and rects:
        with Path(os.environ["MTK_GLES_RECTS"]).open("x") as stream:
            for rect in rects:
                print(*rect, file=stream)
    require(
        len(outputs) == expected,
        f"expected {expected} GLES readbacks, observed {len(outputs)}",
    )
    kind = (
        "SSBO" if player.ssbo and not player.swaps and not player.readbacks else "RGBA8"
    )
    if outputs is player.readbacks and player.read_format in (0x80E1, "mixed"):
        kind = "mixed" if player.read_format == "mixed" else "BGRA8"
    if player.typed_rects and len(player.read_rects) == len(outputs):
        if not player.readbacks and len(player.typed_formats) == 1:
            return b"".join(outputs), next(iter(player.typed_formats))
        return b"".join(outputs), "mixed"
    return b"".join(outputs), ("compute" if player.mixed else kind)


def play(path, frames=1):
    return play_with_format(path, frames)[0]
