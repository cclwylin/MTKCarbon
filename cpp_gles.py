"""Generate editable GLES C++ from the validated native calls of one pbuffer frame."""

import ctypes as C
from hashlib import sha256
import math
from pathlib import Path
import re
import shutil
import struct

import gles_play as gl
from cpp_export import sidecar
from gles_play import require


# All object names belong to a GL namespace and refer to handles created at run time.
OBJECT_ARGS = {
    "glBindBuffer": {1: "Buffers"}, "glBindVertexArray": {0: "VertexArrays"},
    "glBindTexture": {1: "Textures"}, "glBindSampler": {1: "Samplers"},
    "glBindFramebuffer": {1: "Framebuffers"}, "glBindRenderbuffer": {1: "Renderbuffers"},
    "glBindBufferBase": {2: "Buffers"}, "glBindBufferRange": {2: "Buffers"},
    "glBindVertexBuffer": {1: "Buffers"},
    "glFramebufferTexture2D": {3: "Textures"}, "glFramebufferTextureLayer": {2: "Textures"},
    "glFramebufferTexture": {2: "Textures"}, "glFramebufferRenderbuffer": {3: "Renderbuffers"},
    "glCompileShader": {0: "Shader"}, "glDeleteShader": {0: "Shader"},
    "glAttachShader": {0: "Program", 1: "Shader"}, "glDetachShader": {0: "Program", 1: "Shader"},
    "glLinkProgram": {0: "Program"}, "glUseProgram": {0: "Program"},
    "glDeleteProgram": {0: "Program"}, "glBindAttribLocation": {0: "Program"},
    "glProgramParameteri": {0: "Program"}, "glSamplerParameteri": {0: "Samplers"},
    "glSamplerParameterf": {0: "Samplers"},
    "glBeginQuery": {1: "Queries"}, "glBindImageTexture": {1: "Textures"},
    "glBindTransformFeedback": {1: "TransformFeedbacks"}, "glUniformBlockBinding": {0: "Program"},
}
ARRAY_OBJECTS = {"Buffers", "Textures", "VertexArrays", "Framebuffers", "Renderbuffers",
                 "Samplers", "Queries", "TransformFeedbacks"}
SCALARS = {"gl" + name for name, _ in gl.SCALAR.values() if not name.endswith(("EXT", "KHR"))}
SCALARS.update({
    "glTexParameteri", "glTexParameterf", "glTexStorage2D", "glTexStorage3D",
    "glTexStorage2DMultisample", "glTexStorage3DMultisample", "glReadBuffer",
    "glRenderbufferStorage", "glRenderbufferStorageMultisample", "glBlitFramebuffer",
    "glCopyTexImage2D", "glCopyTexSubImage2D", "glCopyTexSubImage3D", "glClearBufferfi",
    "glMemoryBarrier", "glVertexAttribBinding", "glVertexAttribFormat", "glVertexAttribIFormat",
    "glVertexBindingDivisor", "glCopyBufferSubData", "glDispatchCompute", "glDispatchComputeIndirect",
})
UPLOADS = {
    "glVertexAttribPointer", "glVertexAttribIPointer", "glBufferData", "glBufferSubData",
    "glTexImage2D", "glTexSubImage2D", "glTexImage3D", "glTexSubImage3D",
    "glCompressedTexImage2D", "glCompressedTexSubImage2D",
    "glCompressedTexImage3D", "glCompressedTexSubImage3D",
}
DRAWS = {
    "glDrawArrays", "glDrawArraysInstanced", "glDrawElements", "glDrawElementsInstanced",
    "glDrawRangeElements", "glDrawElementsBaseVertex", "glDrawRangeElementsBaseVertex",
    "glDrawElementsInstancedBaseVertex", "glDrawArraysIndirect", "glDrawElementsIndirect",
}
ENUMS = {
    0x1400: "GL_BYTE", 0x1401: "GL_UNSIGNED_BYTE", 0x1402: "GL_SHORT", 0x1403: "GL_UNSIGNED_SHORT",
    0x1404: "GL_INT", 0x1405: "GL_UNSIGNED_INT", 0x1406: "GL_FLOAT",
    0x8892: "GL_ARRAY_BUFFER", 0x8893: "GL_ELEMENT_ARRAY_BUFFER", 0x88E0: "GL_STREAM_DRAW",
    0x88E4: "GL_STATIC_DRAW", 0x88E8: "GL_DYNAMIC_DRAW", 0x8A11: "GL_UNIFORM_BUFFER",
    0x0DE1: "GL_TEXTURE_2D", 0x806F: "GL_TEXTURE_3D", 0x1907: "GL_RGB", 0x1908: "GL_RGBA",
    0x8058: "GL_RGBA8", 0x2801: "GL_TEXTURE_MIN_FILTER", 0x2800: "GL_TEXTURE_MAG_FILTER",
    0x2600: "GL_NEAREST", 0x2601: "GL_LINEAR", 0x2802: "GL_TEXTURE_WRAP_S",
    0x2803: "GL_TEXTURE_WRAP_T", 0x2901: "GL_REPEAT", 0x812F: "GL_CLAMP_TO_EDGE",
}
ENUM_ARGS = {
    "glBindBuffer": (0,), "glBufferData": (0, 3), "glBufferSubData": (0,),
    "glBindTexture": (0,), "glTexParameteri": (0, 1, 2), "glTexParameterf": (0, 1),
    "glTexImage2D": (0, 2, 6, 7), "glTexSubImage2D": (0, 6, 7),
    "glTexImage3D": (0, 2, 7, 8), "glTexSubImage3D": (0, 8, 9),
    "glVertexAttribPointer": (2,), "glVertexAttribIPointer": (2,),
    **{draw: (4 if "Range" in draw else 2,) for draw in DRAWS if "Elements" in draw},
}
PRIMITIVES = ("GL_POINTS", "GL_LINES", "GL_LINE_LOOP", "GL_LINE_STRIP", "GL_TRIANGLES",
              "GL_TRIANGLE_STRIP", "GL_TRIANGLE_FAN")


def quoted(data):
    # Only ASCII syntax generated here can end a literal, including for arbitrary shader bytes.
    return '"' + "".join(chr(b) if 32 <= b < 127 and b not in (34, 92)
                         else "\\n" if b == 10 else f"\\{b:03o}" for b in data) + '"'


def scalar(kind, value):
    if kind == "f":
        if math.isfinite(value):
            return repr(value) + "f"
        # NaNs and infinities are valid shader inputs with no decimal literal.
        bits, = struct.unpack("<I", struct.pack("<f", value))
        return f"floatFromBits(0x{bits:08x}u)"
    if kind == "b":
        return "GL_TRUE" if value else "GL_FALSE"
    require(kind in "uiqQ" and isinstance(value, int), "unsupported GLES scalar")
    return str(value)


class Commands:
    """Observe the calls after decoding and validation, never serialize host addresses."""

    def __init__(self, ctx, out):
        self.ctx, self.fn, self.out = ctx, ctx.fn, out
        self.lines = []
        self.objects = {}
        self.locations = {}
        self.blocks = {}
        self.counts = {}
        self.generated = {}
        self.first_clear = self.first_work = None
        self.after_shaders = 0
        self.assets = {}
        self.asset_size = 0
        self.config = None
        self.read = None
        self.draws = 0

    def emit(self, code):
        self.lines.append("    " + code)

    def handle(self, kind, value):
        if not value:
            return "0"
        require((kind, value) in self.objects, f"unknown GLES {kind} name")
        return self.objects[kind, value]

    def trace(self, name, fmt, result=None):
        call = self.fn(name, fmt, result)

        def observed(*args):
            value = call(*args)
            self.capture(name, fmt, args, value)
            return value
        return observed

    def reserve(self, kind, count):
        first = self.counts.get(kind, 0)
        self.counts[kind] = first + count
        return first

    def object_array(self, name, count, ptr):
        generate = name.startswith("glGen")
        kind = name[5:] if generate else name[8:]
        require(kind in ARRAY_OBJECTS and 0 < count <= 64, f"unsupported GLES object array {name}")
        ids = ptr[:] if isinstance(ptr, C.Array) else [ptr._obj.value]
        require(count == len(ids), "invalid GLES object array size")
        if generate:
            first = self.reserve(kind, count)
            for i, obj in enumerate(ids, first):
                self.objects[kind, obj] = f"{kind.lower()}[{i}]"
            if kind in ("Buffers", "VertexArrays"):
                self.generated[len(self.lines)] = [self.objects[kind, obj] for obj in ids]
            self.emit(f"{name}({count}, &{kind.lower()}[{first}]);")
        else:
            values = ", ".join(self.handle(kind, obj) for obj in ids)
            self.emit(f"{{ const GLuint ids[] = {{{values}}}; {name}({count}, ids); }}")
            for obj in ids:
                self.objects.pop((kind, obj), None)

    def uniform(self, location):
        if location == -1:
            return "-1"
        program = self.ctx.objects.get(self.ctx.bound_program)
        require(program, "uniform without a bound GLES program")
        if (program, location) not in self.locations:
            # Some captures contain only numeric setters. Resolve their active
            # names now so editing another uniform need not preserve GL slots.
            count, length = gl.I(), gl.I()
            query = self.fn("glGetProgramiv", "uup")
            query(program, 0x8B86, C.byref(count))
            query(program, 0x8B87, C.byref(length))
            require(0 <= count.value <= 65536 and 0 < length.value <= 65536, "invalid uniform table")
            text, size, kind = C.create_string_buffer(length.value), gl.I(), gl.U()
            active = self.fn("glGetActiveUniform", "uuipppp")
            lookup = self.fn("glGetUniformLocation", "up", gl.I)
            for i in range(count.value):
                active(program, i, length.value, None, C.byref(size), C.byref(kind), text)
                require(0 < size.value <= 65536, "invalid GLES uniform array")
                for index in range(size.value):
                    label = text.value.replace(b"[0]", f"[{index}]".encode(), 1)
                    slot = lookup(program, label)
                    if slot >= 0:
                        self.locations[program, slot] = label
        label = self.locations.get((program, location))
        require(label, f"cannot resolve GLES uniform location {location}")
        return f"glGetUniformLocation({self.handle('Program', program)}, {quoted(label)})"

    def pointer(self, value):
        if value is None or isinstance(value, int):
            if not value:
                return "nullptr"
            return f"reinterpret_cast<const void *>(static_cast<uintptr_t>({value}))"
        require(isinstance(value, (bytes, C.Array)), "unsupported GLES pointer type")
        raw = bytes(value)
        key = sha256(raw).digest()
        if key not in self.assets:
            # Keep all client pointers stable across setup, draws and repeated
            # frames. One aligned arena avoids thousands of small asset files.
            pad = -self.asset_size % 16
            with (self.out / "data0.bin").open("ab" if self.assets else "wb") as file:
                file.write(bytes(pad))
                file.write(raw)
            self.assets[key] = f"uploads.data() + {self.asset_size + pad}"
            self.asset_size += pad + len(raw)
        return self.assets[key]

    def vector(self, name, data):
        if data is None:
            return "", "nullptr"
        kind = ("I" if name.endswith("uiv") or name == "glDrawBuffers" else
                "i" if name.endswith("iv") else "f")
        typ = {"f": "GLfloat", "i": "GLint", "I": "GLuint"}[kind]
        raw = bytes(data)
        if len(raw) % 4 == 1 and raw.endswith(b"\0"):
            raw = raw[:-1]  # ctypes adds a trailing NUL to create_string_buffer().
        require(raw and len(raw) % 4 == 0, f"invalid {name} vector")
        values = ", ".join(scalar("u" if kind == "I" else kind, v)
                           for v, in struct.iter_unpack("<" + kind, raw))
        return f"static const {typ} values[] = {{{values}}};", "values"

    def capture(self, name, fmt, args, result):
        if self.first_work is None:
            if name.startswith("glClearBuffer") or name == "glClear":
                if self.first_clear is None:
                    self.first_clear = len(self.lines)
            if name in DRAWS or name in ("glDispatchCompute", "glDispatchComputeIndirect",
                                         "glBeginQuery", "glBeginTransformFeedback", "glReadPixels"):
                self.first_work = len(self.lines)
        if name == "eglChooseConfig":
            self.config = list(args[1])
        elif name == "eglSwapBuffers":
            self.emit('check(eglSwapBuffers(window->display, window->surface), "swap failed");')
        elif name.startswith("egl"):
            return
        elif name == "glGetError":
            require(not result, "negative GLES probes cannot be exported")
        elif name == "glGetUniformLocation":
            if result >= 0:
                self.locations[args[0], result] = args[1].value if isinstance(args[1], C.Array) else args[1]
        elif name == "glGetUniformBlockIndex":
            if result != 0xFFFFFFFF:
                self.blocks[args[0], result] = args[1].value if isinstance(args[1], C.Array) else args[1]
        elif name == "glMapBufferRange":
            target, offset, size, access = args
            require(result and access == 1, "only read-only GLES maps are supported")
            self.emit(f'check(glMapBufferRange({target}, {offset}, {size}, GL_MAP_READ_BIT) != nullptr, '
                      '"map failed");')
        elif name == "glUnmapBuffer":
            require(result, "invalidated GLES mapping")
            self.emit(f'check(glUnmapBuffer({args[0]}), "unmap failed");')
        elif name == "glTransformFeedbackVaryings":
            program, count, names, mode = args
            require(names and count > 0, "missing transform feedback varyings")
            labels = ", ".join(quoted(names[i]) for i in range(count))
            self.emit(f"{{ const GLchar *names[] = {{{labels}}}; "
                      f"glTransformFeedbackVaryings({self.handle('Program', program)}, {count}, names, {mode}); }}")
        elif name in ("glGetShaderiv", "glGetProgramiv") and args[1] in (0x8B81, 0x8B82):
            require(args[2] and C.cast(args[2], C.POINTER(gl.I))[0], "failed GLES shader compilation or link")
        elif name.startswith(("glGet", "glIs")) or name == "glCheckFramebufferStatus":
            return  # Playback validation queries do not change rendering state.
        elif name == "glReadPixels":
            x, y, w, h, format_, typ, target = args
            require(not self.read, "expected exactly one GLES readback, trim the trace to a single frame")
            require((format_, typ) == (0x1908, 0x1401) and isinstance(target, C.Array)
                    and C.sizeof(target) == w * h * 4, "expected tightly packed RGBA8 client readback")
            self.read = (w, h)
            self.emit(f"glReadPixels({x}, {y}, {w}, {h}, GL_RGBA, GL_UNSIGNED_BYTE, pixels.data());")
        elif name in ("glCreateProgram", "glCreateShader"):
            kind = name[8:]
            var = f"{kind.lower()}[{self.reserve(kind, 1)}]"
            self.objects[kind, result] = var
            stage = {0x8B31: "GL_VERTEX_SHADER", 0x8B30: "GL_FRAGMENT_SHADER"}
            param = stage.get(args[0], hex(args[0])) if args else ""
            self.emit(f"{var} = {name}({param});")
        elif name == "glShaderSource":
            shader, count, sources, lengths = args
            require(sources and lengths and count > 0, "missing GLSL")
            require(all(len(sources[i]) == lengths[i] for i in range(count)), "embedded NUL in GLSL")
            source = b"".join(sources[i] for i in range(count))
            require(source, "empty GLSL")
            var = f"source{len(self.lines)}"
            lines = "\n        ".join(quoted(line) for line in source.splitlines(keepends=True))
            self.emit(f"{{ const GLchar *{var} =\n        {lines};\n"
                      f"      glShaderSource({self.handle('Shader', shader)}, 1, &{var}, nullptr); }}")
        elif name.startswith(("glGen", "glDelete")) and fmt == "ip":
            self.object_array(name, *args)
        else:
            self.command(name, fmt, args)

    def command(self, name, fmt, args):
        uniform = re.fullmatch(r"glUniform(?:[1-4](?:i|ui|f)v?|Matrix[2-4](?:x[2-4])?fv)", name)
        vector = name in ("glTexParameterfv", "glTexParameteriv", "glDrawBuffers",
                          "glClearBufferfv", "glClearBufferiv", "glClearBufferuiv")
        require(name in OBJECT_ARGS or name in SCALARS or name in UPLOADS or name in DRAWS
                or uniform or vector, f"unsupported GLES C++ export call {name}")
        params = []
        declaration = ""
        for i, (kind, value) in enumerate(zip(fmt, args, strict=True)):
            if i in OBJECT_ARGS.get(name, {}):
                arg = self.handle(OBJECT_ARGS[name][i], value)
            elif uniform and i == 0:
                arg = self.uniform(value)
            elif name == "glBindAttribLocation" and i == 2:
                arg = quoted(value.value if isinstance(value, C.Array) else value)
            elif name == "glUniformBlockBinding" and i == 1:
                label = self.blocks.get((args[0], value))
                require(label, "cannot resolve uniform block index")
                arg = f"glGetUniformBlockIndex({params[0]}, {quoted(label)})"
            elif kind == "p" and (uniform or vector):
                if uniform and args[1] == 0:
                    arg = "nullptr"
                else:
                    declaration, arg = self.vector(name, value)
            elif kind == "p":
                arg = self.pointer(value)
            elif i == 0 and name in DRAWS and 0 <= value < len(PRIMITIVES):
                arg = PRIMITIVES[value]
            elif i in ENUM_ARGS.get(name, ()) and value in ENUMS:
                arg = ENUMS[value]
            elif name == "glClear" and value == 0x4000:
                arg = "GL_COLOR_BUFFER_BIT"
            else:
                arg = scalar(kind, value)
            params.append(arg)
        if name in DRAWS:
            self.draws += 1
            self.emit(f"// Draw {self.draws - 1}")
        call = f"{name}({', '.join(params)});"
        self.emit(f"{{ {declaration} {call} }}" if declaration else call)
        if name in ("glCompileShader", "glLinkProgram"):
            self.emit(f"checkShader({params[0]}, {'true' if name == 'glLinkProgram' else 'false'});")
            if name == "glLinkProgram":
                self.locations = {k: v for k, v in self.locations.items() if k[0] != args[0]}
                self.blocks = {k: v for k, v in self.blocks.items() if k[0] != args[0]}
        # Setup can clear an offscreen target before linking the final shaders.
        if self.first_work is None and name in ("glLinkProgram", "glDeleteShader", "glDetachShader"):
            self.after_shaders = len(self.lines)


class Frame(gl.Player):
    def __init__(self, trace, out):
        super().__init__(trace)
        self.commands = Commands(self.ctx, out)
        self.ctx.fn = self.commands.trace
        # A Carbon packet can generate zero, one or many native GL calls.
        self.offsets = [0]
        self.swap_end = None

    def gl(self, op):
        super().gl(op)
        self.offsets.append(len(self.commands.lines))

    def egl(self, op):
        if op == 16:
            require(self.ctx is self.commands.ctx and len(self.contexts) == len(self.surfaces) == 1,
                    "GLES export requires a single pbuffer context")
        super().egl(op)
        self.offsets.append(len(self.commands.lines))
        if op == 20:
            self.swap_end = len(self.offsets) - 1

    def split(self, metadata):
        commands = self.commands
        lines = commands.lines
        start, end = 0, len(lines)
        if metadata:
            regions = metadata["regions"]
            roi = regions.get("frame_roi") or regions["roi"]
            first = roi["first_uid"]
            require(self.swap_end and isinstance(first, int) and 0 <= first < self.swap_end
                    and self.swap_end - 1 == roi["last_uid"],
                    "GLES frame ROI does not match the swap")
            if "checkpoint_buffers" in regions:
                # Reinstall the trim's GPU-written buffer snapshots on every
                # iteration, including the final copy-buffer binding restore.
                count = regions["checkpoint_buffers"]
                require(isinstance(count, int) and 0 < count and 2 * count + 1 <= first,
                        "invalid GLES checkpoint range")
                first -= 2 * count + 1
            start = self.offsets[first]
        if self.swap_end:
            end = self.offsets[self.swap_end]
        if not start:
            # A first frame starting at make-current includes resource setup.
            start = commands.first_clear if commands.first_clear is not None else commands.first_work
            start = max(start, commands.after_shaders)
        # Lazy VAO/buffer names that live beyond the frame are reusable.
        # Only reserve names here. Keep the actual binds and uploads in order.
        live = set(commands.objects.values())
        hoisted = {i for i, names in commands.generated.items()
                   if start <= i < end and live.issuperset(names)}
        setup = lines[:start] + [lines[i] for i in sorted(hoisted)]
        frame = [lines[i] for i in range(start, end) if i not in hoisted]
        return setup, frame, lines[end:]


def functions(name, lines):
    # GCC and Clang can spend minutes optimizing a single huge function on
    # trimmed traces retaining hundreds of thousands of setup commands.
    chunks, calls = [], []
    for i in range(0, len(lines), 512):
        fn = f"{name}_{i // 512}"
        chunks.extend((f"static void {fn}() {{", *lines[i:i + 512], "}", ""))
        calls.append(f"    {fn}();")
    return "\n".join(chunks), "\n".join(calls)


def export(trace: Path, out: Path) -> dict:
    player = Frame(trace, out)
    commands = player.commands
    outputs = player.run()
    require(commands.config and commands.read and len(outputs) == 1 and not player.ssbo,
            "expected a single GLES RGBA8 frame")
    width, height = commands.read
    require(len(outputs[0]) == width * height * 4, "GLES output size mismatch")
    config = ", ".join(map(str, commands.config))
    ctx = commands.ctx
    shutil.copyfile(Path(__file__).with_name("cpp_templates") / "gles.hpp", out / "gles.hpp")
    setup, frame, destroy = player.split(sidecar(trace))
    setup_defs, setup_calls = functions("setup", setup)
    frame_defs, frame_calls = functions("render", frame)
    destroy_defs, destroy_calls = functions("destroy", destroy)
    handles = "\n".join(f"inline GLuint {kind.lower()}[{count}] = {{}};"
                        for kind, count in commands.counts.items())
    load = f'    uploads = loadData("data0.bin", {commands.asset_size});' if commands.assets else ""
    (out / "project.hpp").write_text(f"""#pragma once
#include "gles.hpp"
#include <memory>

void init();
void roi();
void teardown();

inline std::unique_ptr<Pbuffer> window;
inline std::vector<GLubyte> pixels, uploads;
{handles}
""")
    (out / "init.cpp").write_text(f"""#include "project.hpp"

{setup_defs}
void init() {{
    const EGLint config[] = {{{config}}};
    window = std::make_unique<Pbuffer>({ctx.width}, {ctx.height}, {3 if ctx.es3 else 2}, config);
    pixels.resize({width} * {height} * 4);
{load}
{setup_calls}
    check(glGetError() == GL_NO_ERROR, "GLES setup failed");
}}

{destroy_defs}
void teardown() {{
{destroy_calls}
    window.reset();
    uploads.clear();
    pixels.clear();
}}
""")
    (out / "roi.cpp").write_text(f"""// One frame per call. RGBA8 goes to stdout, bottom row first.
#include <iostream>
#include "project.hpp"

{frame_defs}
void roi() {{
{frame_calls}
    check(glGetError() == GL_NO_ERROR, "GLES replay failed");
    std::cout.write(reinterpret_cast<const char*>(pixels.data()), pixels.size());
    check(bool(std::cout.flush()), "could not write RGBA8");
}}
""")
    return dict(width=width, height=height, format="RGBA8", row_order="bottom-up",
                draws=commands.draws, bytes=len(outputs[0]), sha256=sha256(outputs[0]).hexdigest())
