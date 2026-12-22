// Linux single-context EGL pbuffer test recorder. The original application
// continues to draw through its own GLES implementation. GPU readbacks
// go only to the optional comparison file. The command log contains inputs.
#include <EGL/egl.h>
#include <GLES3/gl32.h>
#include <dlfcn.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <vector>
#include <map>
#include <memory>
#include <optional>
#include <string>

namespace {
GLint state(GLenum key);
using Proc = __eglMustCastToProperFunctionPointerType;
void *eglLibrary() {
    static void *handle = [] {
        const char *path = std::getenv("MTK_GLES_EGL");
        if (!path || !*path) {
            std::fprintf(stderr, "GLES missing MTK_GLES_EGL host path\n");
            std::abort();
        }
        return dlopen(path, RTLD_NOW | RTLD_LOCAL);
    }();
    return handle;
}
template <typename T> T host(const char *name) {
    auto *handle = eglLibrary();
    auto p = handle ? dlsym(handle, name) : nullptr;
    if (!p) {
        std::fprintf(stderr, "GLES missing host EGL symbol %s\n", name);
        std::abort();
    }
    return reinterpret_cast<T>(p);
}
template <typename T> T gl(const char *name) {
    auto p = host<decltype(&eglGetProcAddress)>("eglGetProcAddress")(name);
    if (!p)
        std::abort();
    return reinterpret_cast<T>(p);
}
FILE *openOutput(const char *key) {
    const char *path = std::getenv(key);
    if (!path)
        return nullptr;
    FILE *file = std::fopen(path, "wbx");
    if (!file) {
        std::perror(key);
        std::abort();
    }
    return file;
}
FILE *commands() {
    static FILE *file = openOutput("MTK_GLES_EVENTS");
    return file;
}
template <class T> void put(T x) {
    if (std::fwrite(&x, sizeof x, 1, commands()) != 1)
        std::abort();
}
template <class... T> void event(uint32_t id, T... args) {
    if (!commands())
        return;
    put(id);
    (put(args), ...);
}
FILE *liveOutput() {
    static FILE *file = openOutput("MTK_GLES_RGBA");
    return file;
}
void recordRect(GLint x, GLint y, GLsizei width, GLsizei height) {
    static FILE *file = openOutput("MTK_GLES_RECTS");
    if (file && (std::fprintf(file, "%d %d %d %d\n", x, y, width, height) < 0 ||
                 std::fflush(file)))
        std::abort();
}
bool dirty = false;
bool colorAttachmentCleared = false;
bool justRead = false;
bool configured = false;

// An unbound FBO retains its texture even after glDeleteTextures, and a
// later bind can reuse that name. Retain the image levels by object lifetime.
// A single layer of a 2D array has the same 2D mip extents as a 2D texture.
struct Level2D {
    GLsizei width, height;
    bool uploaded = false;
};
using Levels2D = std::map<GLint, Level2D>;
using Texture2D = std::shared_ptr<Levels2D>;
std::map<GLuint, Texture2D> textures2D;
std::map<GLuint, GLenum> textureTargets;
std::map<GLuint, std::map<GLenum, Texture2D>> attachments2D;
Texture2D texture2D(GLuint id) {
    auto &obj = textures2D[id];
    if (!obj) obj = std::make_shared<Levels2D>();
    return obj;
}
void attach2D(GLenum target, GLenum attachment, GLuint id) {
    GLint fbo = 0;
    gl<decltype(&glGetIntegerv)>("glGetIntegerv")(
        target == GL_READ_FRAMEBUFFER ? GL_READ_FRAMEBUFFER_BINDING : GL_FRAMEBUFFER_BINDING, &fbo);
    if (!fbo) return;
    if (id)
        attachments2D[fbo][attachment] = texture2D(id);
    else
        attachments2D[fbo].erase(attachment);
}

// The read framebuffer can be larger than the EGL pbuffer.
bool readAttachmentSize(GLint &width, GLint &height, bool &texture, bool &uploaded) {
    auto get = gl<decltype(&glGetIntegerv)>("glGetIntegerv");
    const auto *version = gl<decltype(&glGetString)>("glGetString")(GL_VERSION);
    bool es3 = version && std::strstr(reinterpret_cast<const char *>(version), "OpenGL ES 3.");
    GLenum target = es3 ? GL_READ_FRAMEBUFFER : GL_FRAMEBUFFER;
    GLint fbo = 0, attachment = GL_COLOR_ATTACHMENT0;
    get(es3 ? GL_READ_FRAMEBUFFER_BINDING : GL_FRAMEBUFFER_BINDING, &fbo);
    if (!fbo) return false;
    if (es3) get(GL_READ_BUFFER, &attachment);
    if (attachment < GL_COLOR_ATTACHMENT0) return false;
    auto query = gl<decltype(&glGetFramebufferAttachmentParameteriv)>(
        "glGetFramebufferAttachmentParameteriv");
    GLint kind = 0, id = 0, saved = 0;
    query(target, attachment, GL_FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE, &kind);
    if (kind == GL_TEXTURE) {
        auto fb = attachments2D.find(fbo);
        if (fb == attachments2D.end()) return false;
        auto image = fb->second.find(attachment);
        if (image == fb->second.end()) return false;
        GLint level = 0;
        query(target, attachment, GL_FRAMEBUFFER_ATTACHMENT_TEXTURE_LEVEL, &level);
        auto size = image->second->find(level);
        if (size == image->second->end()) return false;
        texture = true;
        width = size->second.width;
        height = size->second.height;
        uploaded = size->second.uploaded;
        return true;
    }
    if (kind != GL_RENDERBUFFER) return false;
    query(target, attachment, GL_FRAMEBUFFER_ATTACHMENT_OBJECT_NAME, &id);
    get(GL_RENDERBUFFER_BINDING, &saved);
    auto bind = gl<decltype(&glBindRenderbuffer)>("glBindRenderbuffer");
    auto size = gl<decltype(&glGetRenderbufferParameteriv)>("glGetRenderbufferParameteriv");
    if (saved != id) bind(GL_RENDERBUFFER, id);
    size(GL_RENDERBUFFER, GL_RENDERBUFFER_WIDTH, &width);
    size(GL_RENDERBUFFER, GL_RENDERBUFFER_HEIGHT, &height);
    if (saved != id) bind(GL_RENDERBUFFER, saved);
    return true;
}
// PACK_ROW_LENGTH sets the pitch. PACK_SKIP_PIXELS shifts the origin,
// so the skip need not fit in the gap between two consecutive rows.
struct PixelPack {
    size_t row, stride, start, span;
};
bool clientPack(GLsizei w, GLsizei h, size_t pixel, PixelPack &pack) {
    auto get = gl<decltype(&glGetIntegerv)>("glGetIntegerv");
    GLint align = 0, length = 0, rows = 0, pixels = 0;
    get(GL_PACK_ALIGNMENT, &align);
    const auto *actual = gl<decltype(&glGetString)>("glGetString")(GL_VERSION);
    if (!actual)
        return false;
    if (std::strstr(reinterpret_cast<const char *>(actual), "OpenGL ES 3.")) {
        GLint buffer = 0;
        get(GL_PIXEL_PACK_BUFFER_BINDING, &buffer);
        if (buffer)
            return false;
        get(GL_PACK_ROW_LENGTH, &length);
        get(GL_PACK_SKIP_ROWS, &rows);
        get(GL_PACK_SKIP_PIXELS, &pixels);
    }
    constexpr size_t limit = 64u << 20;
    if ((align != 1 && align != 2 && align != 4 && align != 8) || w <= 0 || h <= 0 ||
        (length && length < w) || rows < 0 || pixels < 0 ||
        size_t(length) > limit / pixel || size_t(pixels) > limit / pixel)
        return false;
    pack.row = size_t(w) * pixel;
    size_t bytes = length ? size_t(length) * pixel : pack.row;
    pack.stride = (bytes + align - 1) & ~size_t(align - 1);
    if (size_t(rows) + h - 1 > limit / pack.stride)
        return false;
    pack.start = size_t(rows) * pack.stride + size_t(pixels) * pixel;
    pack.span = pack.start + size_t(h - 1) * pack.stride + pack.row;
    return pack.span <= limit;
}
constexpr GLenum bgraExt = 0x80E1;
void shot(bool read, int w = 0, int h = 0, bool computeSetup = false,
          GLint x = 0, GLint y = 0, const void *pixels = nullptr, bool bgra = false) {
    EGLDisplay d = eglGetCurrentDisplay();
    EGLSurface s = eglGetCurrentSurface(EGL_READ);
    EGLContext c = eglGetCurrentContext();
    EGLint width = 0, height = 0, version = 0;
    if (!d || !s || !c || !eglQuerySurface(d, s, EGL_WIDTH, &width) ||
        !eglQuerySurface(d, s, EGL_HEIGHT, &height) ||
        !eglQueryContext(d, c, EGL_CONTEXT_CLIENT_VERSION, &version) || width < 1 || height < 1 ||
        width > 4096 || height > 4096) {
        event(0xffffffffu);
        return;
    }
    if (commands() && !configured) {
        EGLint id = 0, count = 0;
        EGLConfig config{};
        if (!eglQuerySurface(d, s, EGL_CONFIG_ID, &id)) {
            event(0xffffffffu);
            return;
        }
        const EGLint wanted[] = {EGL_CONFIG_ID, id, EGL_NONE};
        if (!eglChooseConfig(d, wanted, &config, 1, &count) || count != 1) {
            event(0xffffffffu);
            return;
        }
        // 0.17's EGL configuration record includes all standard attributes
        // and the component type from EGL_EXT_pixel_format_float.
        constexpr EGLint keys[] = {
            0x3020, 0x3024, 0x3023, 0x3022, 0x303d, 0x3021, 0x303e, 0x3039, 0x303a, 0x303f, 0x3027,
            0x3028, 0x3042, 0x3025, 0x3029, 0x302c, 0x302a, 0x302b, 0x303c, 0x303b, 0x302d, 0x302e,
            0x302f, 0x3040, 0x3032, 0x3031, 0x3026, 0x3033, 0x3034, 0x3037, 0x3036, 0x3035, 0x3339};
        event(0x101u);
        for (EGLint key : keys) {
            EGLint value = 0;
            if (!eglGetConfigAttrib(d, config, key, &value)) {
                event(0xffffffffu);
                return;
            }
            put(key);
            put(value);
        }
    }
    if (commands())
        configured = true;
    if (computeSetup) {
        event(0x104u, width, height, version);
        return;
    }
    GLint rw = width, rh = height;
    bool texture = false, uploaded = false;
    bool attached = (read || (!commands() && std::getenv("MTK_GLES_RECTS"))) &&
                    readAttachmentSize(rw, rh, texture, uploaded);
    if (rw < 1 || rh < 1 || rw > 4096 || rh > 4096 ||
        (read && (x < 0 || y < 0 || w < 1 || h < 1 || w > rw - x || h > rh - y))) {
        event(0xffffffffu);
        return;
    }
    PixelPack pack{};
    if (read && (!pixels || !clientPack(w, h, 4, pack) || uintptr_t(pixels) > UINTPTR_MAX - pack.span)) {
        event(0xffffffffu);
        return;
    }
    if (bgra) {
        event(0x108u, width, height, version, x, y, w, h, rw, rh);
        width = w;
        height = h;
    } else if (attached) {
        // A texture initialized from client data can be read before the first draw.
        if (read) event(uploaded ? 0x10bu : 0x107u, width, height, version, x, y, w, h, rw, rh);
        width = read ? w : rw;
        height = read ? h : rh;
    } else if (read && (w != width || h != height)) {
        event(0x106u, width, height, version, x, y, w, h);
        width = w;
        height = h;
    } else {
        event(0x100u, width, height, version, int(read));
    }
    // PowerVR can omit glReadPixels during playback. For a swap observation
    // only, let the verifier request the original client channel layout.
    bool swapBGRA = !read && !commands() && std::getenv("MTK_GLES_SWAP_BGRA");
    GLenum format = (bgra || swapBGRA) ? bgraExt : GL_RGBA;
    // Distinguish a real read from a whole attachment observed at swap.
    // rw/rh retain the source dimensions even for a subrectangle.
    static FILE *surfaces = openOutput("MTK_GLES_SURFACES");
    if (surfaces && (std::fprintf(surfaces, "%d %d %d %u\n", int(read), rw, rh, format) < 0 ||
                     std::fflush(surfaces)))
        std::abort();
    static FILE *formats = openOutput("MTK_GLES_FORMATS");
    if (formats && (std::fprintf(formats, "%x%s\n", format, texture ? " texture2d" : "") < 0 ||
                    std::fflush(formats)))
        std::abort();
    recordRect(x, y, width, height);
    if (commands() && std::fflush(commands()))
        std::abort();
    FILE *rgba = liveOutput();
    if (rgba) {
        if (!read && !clientPack(width, height, 4, pack)) {
            event(0xffffffffu);
            return;
        }
        // A real read already populated the client buffer. Only swap
        // observations need a fresh allocation and an extra GL call.
        const auto *src = static_cast<const unsigned char *>(pixels);
        std::vector<unsigned char> data;
        if (!read) {
            data.resize(pack.span);
            gl<decltype(&glReadPixels)>("glReadPixels")(x, y, width, height, format,
                                                        GL_UNSIGNED_BYTE, data.data());
            src = data.data();
        }
        for (int row = 0; row < height; ++row)
            if (std::fwrite(src + pack.start + pack.stride * row, 1, pack.row, rgba) != pack.row)
                std::abort();
        if (std::fflush(rgba))
            std::abort();
    }
    dirty = false;
    justRead = read;
}
} // namespace

#define FORWARD(type, name, decl, args)                                                            \
    extern "C" type EGLAPIENTRY name decl {                                                        \
        static auto fn = host<decltype(&name)>(#name);                                             \
        return fn args;                                                                            \
    }
#include "gles_egl.inc"
#undef FORWARD

// On Mesa surfaceless the PowerVR player picks RGB10_A2 by default.
// Optional test mode exposes only RGBA8 configs during playback.
static EGLBoolean enumerate(EGLDisplay d, const EGLint *attrs, EGLConfig *configs, EGLint capacity,
                            EGLint *count, bool choose) {
    auto query = [&](EGLConfig *out, EGLint n, EGLint *found) {
        if (choose)
            return host<decltype(&eglChooseConfig)>("eglChooseConfig")(d, attrs, out, n, found);
        return host<decltype(&eglGetConfigs)>("eglGetConfigs")(d, out, n, found);
    };
    if (!std::getenv("MTK_GLES_RGBA8") || !count || capacity < 0)
        return query(configs, capacity, count);
    EGLint n = 0;
    if (!query(nullptr, 0, &n))
        return EGL_FALSE;
    std::vector<EGLConfig> list(n);
    if (!query(list.data(), n, &n))
        return EGL_FALSE;
    *count = 0;
    for (EGLint i = 0; i < n; ++i) {
        if (configs && *count == capacity)
            break;
        bool valid = true;
        for (EGLint key : {EGL_RED_SIZE, EGL_GREEN_SIZE, EGL_BLUE_SIZE, EGL_ALPHA_SIZE}) {
            EGLint value = 0;
            if (!eglGetConfigAttrib(d, list[i], key, &value) || value != 8)
                valid = false;
        }
        if (valid && std::getenv("MTK_GLES_D24S8")) {
            EGLint depth = 0, stencil = 0;
            valid = eglGetConfigAttrib(d, list[i], EGL_DEPTH_SIZE, &depth) && depth == 24 &&
                    eglGetConfigAttrib(d, list[i], EGL_STENCIL_SIZE, &stencil) && stencil == 8;
        }
        if (valid) {
            if (configs)
                configs[*count] = list[i];
            ++*count;
        }
    }
    return EGL_TRUE;
}
extern "C" EGLBoolean EGLAPIENTRY eglChooseConfig(EGLDisplay d, const EGLint *attrs,
                                                  EGLConfig *configs, EGLint capacity,
                                                  EGLint *count) {
    return enumerate(d, attrs, configs, capacity, count, true);
}
extern "C" EGLBoolean EGLAPIENTRY eglGetConfigs(EGLDisplay d, EGLConfig *configs, EGLint capacity,
                                                EGLint *count) {
    return enumerate(d, nullptr, configs, capacity, count, false);
}

// The private log uses length-prefixed GLES packets (0x102). Their
// payloads contain only input instructions, object names and host writes.
namespace {
constexpr uint64_t token = 0x10000;
constexpr uint64_t noErrors = 0;
constexpr size_t maxBuffer = 64u << 20;
// Compute-generated meshes can use the full GLES 3.1 SSBO size without
// embedding any data in the capture. Keep the smaller limit for uploads.
constexpr size_t allocationLimit(GLenum target, bool upload) {
    return target == GL_SHADER_STORAGE_BUFFER && !upload ? 128u << 20 : maxBuffer;
}
static_assert(allocationLimit(GL_SHADER_STORAGE_BUFFER, false) == (128u << 20));
static_assert(allocationLimit(GL_SHADER_STORAGE_BUFFER, true) == maxBuffer);
static_assert(allocationLimit(GL_ARRAY_BUFFER, false) == maxBuffer);
struct Packet {
    std::vector<unsigned char> bytes;
    template <class T> void append(T value) {
        static_assert(sizeof value == 4 || sizeof value == 8);
        size_t offset = bytes.size();
        bytes.resize(offset + sizeof value);
        std::memcpy(bytes.data() + offset, &value, sizeof value);
    }
    template <class... Args> Packet(uint32_t code, Args... args) {
        append(0x02000000u | code);
        fields(args...);
    }
    template <class... Args> void fields(Args... args) { (append(args), ...); }
    void blob(const void *ptr, size_t count, size_t unit = 1) {
        append(uint64_t(count));
        const size_t start = bytes.size(), length = count * unit;
        bytes.resize(start + ((length + 3) & ~size_t(3)));
        if (length)
            std::memcpy(bytes.data() + start, ptr, length);
    }
    ~Packet() {
        if (!commands())
            return;
        event(0x102u, uint32_t(bytes.size()));
        if (std::fwrite(bytes.data(), 1, bytes.size(), commands()) != bytes.size())
            std::abort();
    }
};
template <class... Args> void recordGL(unsigned id, Args... args) {
    if (commands())
        Packet(id, args..., noErrors);
}
template <class T> void clearValues(uint32_t code, GLenum buffer, GLint drawbuffer, const T *value) {
    if (!commands()) {
        dirty = true;
        return;
    }
    if (!value) {
        event(0xffffffffu);
        return;
    }
    const bool scalar = (code == 0x97 && buffer == GL_DEPTH) ||
                        (code == 0x98 && buffer == GL_STENCIL);
    GLint limit = 1;
    if (buffer == GL_COLOR && drawbuffer > 0)
        gl<decltype(&glGetIntegerv)>("glGetIntegerv")(GL_MAX_DRAW_BUFFERS, &limit);
    const bool badTarget = buffer != GL_COLOR && !scalar;
    const size_t count = buffer == GL_COLOR ? 4 : 1;
    Packet packet(code, buffer, drawbuffer, token);
    if (badTarget || drawbuffer < 0 || drawbuffer >= limit) {
        // An invalid clear consumes no client values. Preserve the wire width
        // without dereferencing the caller's pointer or marking a color write.
        T unused[4]{};
        packet.blob(unused, count, sizeof(T));
        packet.fields(uint64_t(1), uint32_t(badTarget ? GL_INVALID_ENUM : GL_INVALID_VALUE));
        return;
    }
    dirty = true;
    if (buffer == GL_COLOR)
        colorAttachmentCleared = true;
    packet.blob(value, count, sizeof(T));
    packet.append(noErrors);
}
void clearDepthStencil(GLenum buffer, GLint slot, GLfloat depth, GLint stencil) {
    if (buffer != GL_DEPTH_STENCIL || slot) {
        if (commands())
            Packet(0x96, buffer, slot, depth, stencil, uint64_t(1),
                   uint32_t(buffer != GL_DEPTH_STENCIL ? GL_INVALID_ENUM : GL_INVALID_VALUE));
        return;
    }
    recordGL(0x96, buffer, slot, depth, stencil);
    dirty = true;
}
void names(uint32_t code, GLsizei n, const GLuint *ids, bool create) {
    if (!commands() || !n)
        return;
    const bool bufferNames = code == 28 || code == 49 || code == 29 || code == 50 ||
                             code == 31 || code == 51 || code == 33 || code == 52;
    if (bufferNames && n == -1 && !ids) {
        Packet(code, n, uint64_t(0), uint64_t(1), uint32_t(GL_INVALID_VALUE));
        return;
    }
    if (n < 0 || n > 4096 || !ids) {
        event(0xffffffffu);
        return;
    }
    Packet packet(code, n, token);
    if (create)
        packet.append(noErrors);
    packet.blob(ids, n, sizeof(GLuint));
    if (!create)
        packet.append(noErrors);
}
void resultBytes(const void *ptr, size_t size) {
    event(0x103u, uint32_t(size));
    if (FILE *file = liveOutput()) {
        if (std::fwrite(ptr, 1, size, file) != size || std::fflush(file))
            std::abort();
    }
}
void observeFeedback(GLintptr offset, GLsizeiptr length, const void *ptr) {
    // The comparison stream is separate from the command archive and image
    // readbacks. Only successful application read maps expose feedback bytes.
    static FILE *file = openOutput("MTK_GLES_TF");
    if (!file)
        return;
    const uint64_t range[] = {uint64_t(offset), uint64_t(length)};
    if (std::fwrite(range, sizeof(range), 1, file) != 1 ||
        std::fwrite(ptr, 1, size_t(length), file) != size_t(length) || std::fflush(file))
        std::abort();
}
// Only the buffer-state probes opt in. Other workloads keep their ordinary
// map observers and do not turn feedback reads into additional results.
bool stateMap(GLenum target) {
    static const bool enabled = [] {
        const char *value = std::getenv("MTK_GLES_STATE_MAPS");
        return value && !std::strcmp(value, "1");
    }();
    return enabled && (target == GL_ARRAY_BUFFER || target == GL_COPY_READ_BUFFER ||
                       target == GL_TRANSFORM_FEEDBACK_BUFFER || target == GL_UNIFORM_BUFFER);
}
// The read-only buffer probes have no draw or dispatch to start a typed stream.
bool bufferRead(GLenum target) {
    static const bool enabled = [] {
        const char *value = std::getenv("MTK_GLES_BUFFER_READ");
        return value && !std::strcmp(value, "1");
    }();
    return enabled && (target == GL_ARRAY_BUFFER || target == GL_ELEMENT_ARRAY_BUFFER ||
                       target == GL_COPY_READ_BUFFER || target == GL_COPY_WRITE_BUFFER ||
                       target == GL_PIXEL_PACK_BUFFER || target == GL_PIXEL_UNPACK_BUFFER ||
                       target == GL_TRANSFORM_FEEDBACK_BUFFER || target == GL_UNIFORM_BUFFER);
}
bool bufferTarget(GLenum target) {
    const bool copyProbe = (target == GL_COPY_READ_BUFFER || target == GL_COPY_WRITE_BUFFER) &&
                           std::getenv("MTK_GLES_DEBUG_MAP");
    return stateMap(target) || bufferRead(target) || copyProbe ||
           target == GL_SHADER_STORAGE_BUFFER || target == GL_UNIFORM_BUFFER ||
           target == GL_ATOMIC_COUNTER_BUFFER || target == GL_DISPATCH_INDIRECT_BUFFER ||
           target == GL_PIXEL_PACK_BUFFER || target == GL_PIXEL_UNPACK_BUFFER || target == GL_ARRAY_BUFFER ||
           target == GL_ELEMENT_ARRAY_BUFFER || target == GL_DRAW_INDIRECT_BUFFER ||
           target == GL_TRANSFORM_FEEDBACK_BUFFER || target == GL_TEXTURE_BUFFER;
}
// A buffer initialized through a copy target may subsequently be bound as a
// vertex or index array. Keep copy reads restricted to the explicit probes.
bool copyWriteMap(GLenum target, GLbitfield access) {
    return (target == GL_COPY_READ_BUFFER || target == GL_COPY_WRITE_BUFFER) &&
           ((access & (GL_MAP_READ_BIT | GL_MAP_WRITE_BIT)) == GL_MAP_WRITE_BIT ||
            access == (GL_MAP_READ_BIT | GL_MAP_WRITE_BIT));
}
// ES 3.0 allows different binding points for the same buffer. Only the
// copy targets happen to have the same enum as their binding query.
GLenum bufferBinding(GLenum target) {
    switch (target) {
    case GL_ARRAY_BUFFER: return GL_ARRAY_BUFFER_BINDING;
    case GL_ELEMENT_ARRAY_BUFFER: return GL_ELEMENT_ARRAY_BUFFER_BINDING;
    case GL_COPY_READ_BUFFER: return GL_COPY_READ_BUFFER_BINDING;
    case GL_COPY_WRITE_BUFFER: return GL_COPY_WRITE_BUFFER_BINDING;
    case GL_PIXEL_PACK_BUFFER: return GL_PIXEL_PACK_BUFFER_BINDING;
    case GL_PIXEL_UNPACK_BUFFER: return GL_PIXEL_UNPACK_BUFFER_BINDING;
    case GL_TRANSFORM_FEEDBACK_BUFFER: return GL_TRANSFORM_FEEDBACK_BUFFER_BINDING;
    case GL_TEXTURE_BUFFER: return GL_TEXTURE_BUFFER_BINDING;
    case GL_UNIFORM_BUFFER: return GL_UNIFORM_BUFFER_BINDING;
    default: return GL_NONE;
    }
}
struct Mapping {
    GLenum target;
    void *address;
    size_t length;
    GLbitfield access;
    GLuint flushBuffer;
};
Mapping mapped{};
bool compute = false;
bool graphics = false;
bool textureBound = false;
bool pboBound = false;
bool framebufferBound = false;
bool usedActiveShaderProgram = false;
GLint activeTexture = GL_TEXTURE0;
void setupTypedGraphics() {
    // Register graphics metadata before the first typed read, without a
    // synthetic swap that would convert the client's typed channels to RGBA8.
    static bool typedGraphics = false;
    // Renderbuffer copies can start with color clears and use no shaders.
    if (commands() && (graphics || colorAttachmentCleared) && !compute && !typedGraphics) {
        shot(false, 0, 0, true);
        typedGraphics = true;
    }
}
void recordRead(GLint x, GLint y, GLsizei w, GLsizei h, GLenum fmt, GLenum type, void *dst) {
    // Negative read probes leave the client buffer untouched. Preserve the
    // application's error flag, and never send the old bytes to the observer.
    if (dst && !pboBound && !x && !y && (w == 1 || w == -1) && (h == 1 || h == -1)) {
        GLenum error = GL_NO_ERROR;
        const bool packedRGBA = type == GL_UNSIGNED_SHORT_4_4_4_4 ||
                                type == GL_UNSIGNED_SHORT_5_5_5_1;
        if ((w < 0 || h < 0) && fmt == GL_RGBA && type == GL_UNSIGNED_BYTE) {
            error = GL_INVALID_VALUE;
        } else if (w == 1 && h == 1 &&
                   ((fmt == GL_LUMINANCE_ALPHA && type == GL_UNSIGNED_SHORT_4_4_4_4) ||
                    ((fmt == GL_ALPHA || fmt == GL_RGB) && packedRGBA) ||
                    ((fmt == GL_ALPHA || fmt == GL_RGBA) && type == GL_UNSIGNED_SHORT_5_6_5))) {
            error = GL_INVALID_OPERATION;
        } else if (w == 1 && h == 1 && fmt == GL_RGBA &&
                   (type == GL_UNSIGNED_BYTE || type == GL_UNSIGNED_SHORT ||
                    type == GL_FLOAT || type == GL_INT)) {
            auto version = gl<decltype(&glGetString)>("glGetString")(GL_VERSION);
            const bool es3 = version && std::strstr(reinterpret_cast<const char *>(version), "OpenGL ES 3.");
            const GLenum target = es3 ? GL_READ_FRAMEBUFFER : GL_FRAMEBUFFER;
            auto get = gl<decltype(&glGetIntegerv)>("glGetIntegerv");
            GLint read = 0;
            get(es3 ? GL_READ_FRAMEBUFFER_BINDING : GL_FRAMEBUFFER_BINDING, &read);
            if (read) {
                const GLenum status = gl<decltype(&glCheckFramebufferStatus)>("glCheckFramebufferStatus")(target);
                if (status == GL_FRAMEBUFFER_INCOMPLETE_MISSING_ATTACHMENT) {
                    error = GL_INVALID_FRAMEBUFFER_OPERATION;
                } else if (es3 && status == GL_FRAMEBUFFER_COMPLETE) {
                    // SAMPLE_BUFFERS reflects the draw FBO. Only use it for
                    // a read if both bindings select the same object.
                    GLint draw = 0, samples = 0, slot = 0;
                    get(GL_DRAW_FRAMEBUFFER_BINDING, &draw);
                    if (draw == read)
                        get(GL_SAMPLE_BUFFERS, &samples);
                    get(GL_READ_BUFFER, &slot);
                    if (samples > 0 || (type == GL_UNSIGNED_SHORT && slot == GL_NONE)) {
                        error = GL_INVALID_OPERATION;
                    } else if (slot >= GL_COLOR_ATTACHMENT0 && type == GL_UNSIGNED_SHORT) {
                        // EXT_texture_norm16 allows RGBA/UNSIGNED_SHORT on normalized
                        // 16-bit images even when the implementation prefers RED.
                        auto query = gl<decltype(&glGetFramebufferAttachmentParameteriv)>(
                            "glGetFramebufferAttachmentParameteriv");
                        GLint kind = 0;
                        query(target, slot, GL_FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE, &kind);
                        if (kind == GL_NONE) {
                            error = GL_INVALID_OPERATION;
                        } else {
                            GLint preferred = 0, component = 0, bits = 0;
                            get(GL_IMPLEMENTATION_COLOR_READ_TYPE, &preferred);
                            query(target, slot, GL_FRAMEBUFFER_ATTACHMENT_COMPONENT_TYPE, &component);
                            query(target, slot, GL_FRAMEBUFFER_ATTACHMENT_RED_SIZE, &bits);
                            if (preferred != GL_UNSIGNED_SHORT &&
                                (component != GL_UNSIGNED_NORMALIZED || bits != 16))
                                error = GL_INVALID_OPERATION;
                        }
                    } else if (slot >= GL_COLOR_ATTACHMENT0 && (type == GL_FLOAT || type == GL_INT)) {
                        GLint component = 0;
                        auto query = gl<decltype(&glGetFramebufferAttachmentParameteriv)>(
                            "glGetFramebufferAttachmentParameteriv");
                        query(target, slot, GL_FRAMEBUFFER_ATTACHMENT_COMPONENT_TYPE, &component);
                        if ((type == GL_FLOAT && (component == GL_INT || component == GL_UNSIGNED_INT ||
                                                  component == GL_UNSIGNED_NORMALIZED)) ||
                            (type == GL_INT && component == GL_FLOAT))
                            error = GL_INVALID_OPERATION;
                    }
                }
            }
        }
        if (error) {
            if (commands())
                Packet(92, x, y, w, h, fmt, type, token, uint64_t(1), error);
            return;
        }
    }
    if (fmt == bgraExt && type == GL_UNSIGNED_BYTE && !pboBound && dst) {
        shot(true, w, h, false, x, y, dst, true);
        return;
    }
    const bool normalized = fmt == GL_RGBA && type == GL_UNSIGNED_BYTE;
    if (normalized && !pboBound) {
        shot(true, w, h, false, x, y, dst);
        return;
    }
    const bool typed = (fmt == GL_RGBA && (type == GL_FLOAT || type == GL_UNSIGNED_SHORT)) ||
                       (fmt == GL_RGBA_INTEGER && (type == GL_INT || type == GL_UNSIGNED_INT));
    const int limit = normalized ? 4096 : 1024;
    if ((!typed && !normalized) || x < 0 || y < 0 || w < 1 || h < 1 || w > limit || h > limit) {
        event(0xffffffffu);
        return;
    }
    auto get = gl<decltype(&glGetIntegerv)>("glGetIntegerv");
    GLint pack = 0;
    get(GL_PIXEL_PACK_BUFFER_BINDING, &pack);
    if ((pack != 0) != pboBound || (pboBound ? dst != nullptr : dst == nullptr)) {
        event(0xffffffffu);
        return;
    }
    if (pboBound) {
        // The PBO verifier handles tightly packed images at offset zero only.
        GLint alignment = 0;
        get(GL_PACK_ALIGNMENT, &alignment);
        if (normalized && alignment == 8 && (w & 1)) {
            event(0xffffffffu);
            return;
        }
        for (GLenum key : {GL_PACK_ROW_LENGTH, GL_PACK_SKIP_ROWS, GL_PACK_SKIP_PIXELS}) {
            GLint value = 0;
            get(key, &value);
            if (value) {
                event(0xffffffffu);
                return;
            }
        }
        // With a pack buffer, NULL means offset zero. Keep the transfer and
        // map in the trace, and count only the subsequent client-memory read.
        recordGL(92, x, y, w, h, fmt, type, uint64_t(0));
        return;
    }
    PixelPack layout{};
    if (!clientPack(w, h, type == GL_UNSIGNED_SHORT ? 8 : 16, layout) || uintptr_t(dst) > UINTPTR_MAX - layout.span) {
        event(0xffffffffu);
        return;
    }
    setupTypedGraphics();
    recordGL(92, x, y, w, h, fmt, type, token, uint64_t(0));
    recordRect(x, y, w, h);
    const auto *src = static_cast<const unsigned char *>(dst) + layout.start;
    if (layout.row == layout.stride) {
        resultBytes(src, layout.row * h);
    } else {
        std::vector<unsigned char> data(layout.row * h);
        for (int row = 0; row < h; ++row)
            std::memcpy(data.data() + layout.row * row, src + layout.stride * row, layout.row);
        resultBytes(data.data(), data.size());
    }
}
} // namespace

extern "C" GLuint GL_APIENTRY glCreateProgram() {
    GLuint id = gl<decltype(&glCreateProgram)>("glCreateProgram")();
    if (commands())
        Packet(25, noErrors, id);
    return id;
}
static bool shaderStage(GLenum type) {
    if (type == GL_VERTEX_SHADER || type == GL_FRAGMENT_SHADER || type == GL_GEOMETRY_SHADER ||
        type == GL_TESS_CONTROL_SHADER || type == GL_TESS_EVALUATION_SHADER)
        graphics = true;
    else if (type != GL_COMPUTE_SHADER)
        return false;
    return true;
}
// Negative probes defer their error field until the application's own glGetError.
static bool awaitingProbeError = false;
static bool fragmentProbe() {
    return commands() && std::getenv("MTK_GLES_FRAGMENT_PROBE");
}
// The attribute and draw cases have different setup calls. Keep successful
// setters in the draw setup on the ordinary recording path.
enum class VertexProbe { Attributes, Draw };
static bool vertexProbe(VertexProbe probe) {
    const char *mode = commands() ? std::getenv("MTK_GLES_VERTEX_PROBE") : nullptr;
    return mode && !std::strcmp(mode, probe == VertexProbe::Attributes ? "1" : "2");
}
static bool shaderProbe() {
    return commands() && std::getenv("MTK_GLES_SHADER_PROBE");
}
static void rejectShaderCall(uint32_t op, GLuint a, GLuint b = 0, GLuint c = 0) {
    event(0x112u, op, a, b, c);
    awaitingProbeError = true;
}
extern "C" GLuint GL_APIENTRY glCreateShader(GLenum type) {
    GLuint id = gl<decltype(&glCreateShader)>("glCreateShader")(type);
    if (commands()) {
        if (!shaderStage(type)) {
            if (shaderProbe() && type == 0xffffffffu && !id)
                rejectShaderCall(26, type);
            else
                event(0x105u);
            return id;
        }
        Packet(26, type, noErrors, id);
    }
    return id;
}
// glShaderSource and glCreateShaderProgramv share the string-array layout.
// Only glShaderSource includes an optional array of explicit lengths.
static bool shaderSources(Packet &packet, GLsizei count, const GLchar *const *src,
                          const GLint *lengths) {
    if (count < 1 || count > 64 || !src)
        return false;
    packet.fields(token, uint64_t(count));
    size_t total = 0;
    for (int i = 0; i < count; i++) {
        if (!src[i])
            return false;
        size_t n = lengths && lengths[i] >= 0 ? size_t(lengths[i]) : std::strlen(src[i]);
        if (n > (1u << 20) - total)
            return false;
        total += n;
        packet.append(token);
        packet.blob(src[i], n);
    }
    return true;
}
extern "C" void GL_APIENTRY glShaderSource(GLuint shader, GLsizei count, const GLchar *const *src,
                                           const GLint *lengths) {
    gl<decltype(&glShaderSource)>("glShaderSource")(shader, count, src, lengths);
    if (!commands())
        return;
    if (shaderProbe() && (count == 0 || count == -1) && !src && !lengths) {
        rejectShaderCall(98, shader, uint32_t(count));
        return;
    }
    Packet packet(98, shader, count);
    if (!shaderSources(packet, count, src, lengths)) {
        event(0xffffffffu);
        return;
    }
    packet.append(lengths ? token : uint64_t(0));
    if (lengths)
        packet.blob(lengths, count, 4);
    packet.append(noErrors);
}
extern "C" void GL_APIENTRY glCompileShader(GLuint shader) {
    gl<decltype(&glCompileShader)>("glCompileShader")(shader);
    if (!commands())
        return;
    if (shaderProbe() && !gl<decltype(&glIsShader)>("glIsShader")(shader)) {
        // Do not emit an additional error by querying a nonexistent object.
        rejectShaderCall(20, shader);
        return;
    }
    GLint success = 0;
    gl<decltype(&glGetShaderiv)>("glGetShaderiv")(shader, GL_COMPILE_STATUS, &success);
    // A failed compile can be the expected result of a preprocessor test.
    Packet packet(20, shader, noErrors, uint32_t(success));
    if (success) {
        packet.append(uint64_t(0));
        return;
    }
    GLint capacity = 0;
    gl<decltype(&glGetShaderiv)>("glGetShaderiv")(shader, GL_INFO_LOG_LENGTH, &capacity);
    if (capacity < 0 || capacity > (1 << 20)) {
        event(0xffffffffu);
        return;
    }
    std::vector<GLchar> log(capacity);
    GLsizei written = 0;
    if (capacity)
        gl<decltype(&glGetShaderInfoLog)>("glGetShaderInfoLog")(shader, capacity, &written,
                                                                log.data());
    if (written < 0 || written > capacity) {
        event(0xffffffffu);
        return;
    }
    packet.blob(log.data(), written);
}
namespace {
// A player re-links captured source on its own driver. Reflect the live program
// so it can look up recorded uniform locations and block indices by name.
bool reflect(Packet &record, GLuint program) {
    const auto programInfo = gl<decltype(&glGetProgramiv)>("glGetProgramiv");
    const auto uniformInfo = gl<decltype(&glGetActiveUniform)>("glGetActiveUniform");
    const auto uniformLocation = gl<decltype(&glGetUniformLocation)>("glGetUniformLocation");
    const auto interfaceInfo = gl<decltype(&glGetProgramInterfaceiv)>("glGetProgramInterfaceiv");
    const auto resource = gl<decltype(&glGetProgramResourceiv)>("glGetProgramResourceiv");
    const auto resourceName = gl<decltype(&glGetProgramResourceName)>("glGetProgramResourceName");
    GLchar name[4096];
    GLint n = 0;
    if (graphics) {
        programInfo(program, GL_ACTIVE_ATTRIBUTES, &n);
        if (n < 0 || n > 64)
            return false;
        if (n)
            record.fields(0x44fu, uint64_t(n));
        const auto attribute = gl<decltype(&glGetActiveAttrib)>("glGetActiveAttrib");
        const auto location = gl<decltype(&glGetAttribLocation)>("glGetAttribLocation");
        for (GLint i = 0; i < n; ++i) {
            GLsizei length = 0;
            GLint count = 0;
            GLenum type = 0;
            attribute(program, i, sizeof name, &length, &count, &type, name);
            if (length <= 0 || length >= int(sizeof name) - 1 || count != 1)
                return false;
            record.blob(name, length);
            record.fields(type, count, location(program, name));
        }
    }
    programInfo(program, GL_ACTIVE_UNIFORMS, &n);
    if (n < 0 || n > 256)
        return false;
    if (n)
        record.fields(0x44eu, uint64_t(n));
    for (GLint i = 0; i < n; ++i) {
        GLsizei length = 0;
        GLint count = 0;
        GLenum kind = 0;
        uniformInfo(program, i, sizeof name, &length, &count, &kind, name);
        if (length <= 0 || length >= int(sizeof name) - 1 || count < 1 || count > 65536)
            return false;
        std::string base(name, length);
        if (base.size() >= 3 && base.compare(base.size() - 3, 3, "[0]") == 0)
            base.resize(base.size() - 3);
        record.blob(base.data(), base.size());
        record.fields(kind, uint64_t(count));
        for (GLint j = 0; j < count; ++j) {
            auto elem = count == 1 ? base : base + "[" + std::to_string(j) + "]";
            record.append(uniformLocation(program, elem.c_str()));
        }
    }
    // Query only stages available in this context. Geometry and tessellation
    // properties are core in ES 3.2 but optional extensions in ES 3.1.
    GLenum keys[9] = {GL_BUFFER_BINDING, GL_BUFFER_DATA_SIZE, GL_NUM_ACTIVE_VARIABLES,
                      GL_REFERENCED_BY_COMPUTE_SHADER, GL_REFERENCED_BY_VERTEX_SHADER,
                      GL_REFERENCED_BY_FRAGMENT_SHADER};
    GLbitfield bits[9] = {0, 0, 0, GL_COMPUTE_SHADER_BIT, GL_VERTEX_SHADER_BIT,
                          GL_FRAGMENT_SHADER_BIT};
    GLsizei keyCount = 6;
    if (graphics) {
        const auto getString = gl<decltype(&glGetString)>("glGetString");
        const auto *v = reinterpret_cast<const char *>(getString(GL_VERSION));
        if (!v)
            return false;
        if (std::strstr(v, "OpenGL ES 2.") || std::strstr(v, "OpenGL ES 3.0")) {
            record.append(0u);
            return true;
        }
        const bool core = std::strstr(v, "OpenGL ES 3.2");
        const char *ext = core ? nullptr : reinterpret_cast<const char *>(getString(GL_EXTENSIONS));
        if (core || (ext && (std::strstr(ext, "GL_EXT_geometry_shader") ||
                             std::strstr(ext, "GL_OES_geometry_shader")))) {
            keys[keyCount] = GL_REFERENCED_BY_GEOMETRY_SHADER;
            bits[keyCount++] = GL_GEOMETRY_SHADER_BIT;
        }
        if (core || (ext && (std::strstr(ext, "GL_EXT_tessellation_shader") ||
                             std::strstr(ext, "GL_OES_tessellation_shader")))) {
            keys[keyCount] = GL_REFERENCED_BY_TESS_CONTROL_SHADER;
            bits[keyCount++] = GL_TESS_CONTROL_SHADER_BIT;
            keys[keyCount] = GL_REFERENCED_BY_TESS_EVALUATION_SHADER;
            bits[keyCount++] = GL_TESS_EVALUATION_SHADER_BIT;
        }
    }
    for (GLenum section : {GL_UNIFORM_BLOCK, GL_SHADER_STORAGE_BLOCK}) {
        const bool storage = section == GL_SHADER_STORAGE_BLOCK;
        interfaceInfo(program, section, GL_ACTIVE_RESOURCES, &n);
        if (n < 0 || n > 256)
            return false;
        if (n)
            record.fields(storage ? 0x451u : 0x450u, uint64_t(n));
        for (GLint i = 0; i < n; ++i) {
            GLsizei length = 0;
            resourceName(program, section, i, sizeof name, &length, name);
            if (length <= 0 || length >= int(sizeof name) - 1)
                return false;
            record.blob(name, length);
            GLint values[9] = {};
            GLsizei written = 0;
            resource(program, section, i, keyCount, keys, keyCount, &written, values);
            GLint count = values[2];
            // One UBO may contain the entire active uniform table.
            if (written != keyCount || count < 0 || count > (storage ? 128 : 256))
                return false;
            uint32_t stages = 0;
            for (GLsizei k = 3; k < keyCount; ++k)
                if (values[k]) stages |= bits[k];
            record.fields(values[0], values[1], stages, uint64_t(count));
            constexpr GLenum fields = GL_ACTIVE_VARIABLES;
            std::vector<GLint> ids(count);
            if (count) {
                resource(program, section, i, 1, &fields, count, &written, ids.data());
                if (written != count)
                    return false;
            }
            for (GLint j = 0; j < count; ++j) {
                GLint index = ids[j];
                record.append(index);
                if (storage) {
                    resourceName(program, GL_BUFFER_VARIABLE, index, sizeof name, &length, name);
                    if (length <= 0 || length >= int(sizeof name) - 1)
                        return false;
                    record.blob(name, length);
                }
                constexpr GLenum props[] = {GL_TYPE,
                                            GL_OFFSET,
                                            GL_TOP_LEVEL_ARRAY_SIZE,
                                            GL_TOP_LEVEL_ARRAY_STRIDE,
                                            GL_ARRAY_SIZE,
                                            GL_ARRAY_STRIDE,
                                            GL_MATRIX_STRIDE,
                                            GL_IS_ROW_MAJOR};
                constexpr GLenum uboProps[] = {GL_OFFSET, GL_ARRAY_STRIDE, GL_MATRIX_STRIDE,
                                               GL_IS_ROW_MAJOR};
                GLint properties[8] = {};
                const GLint size = storage ? 8 : 4;
                resource(program, storage ? GL_BUFFER_VARIABLE : GL_UNIFORM, index, size,
                         storage ? props : uboProps, size, nullptr, properties);
                for (GLint k = 0; k < size; ++k)
                    record.append(properties[k]);
            }
        }
    }
    record.append(0u);
    return true;
}
} // namespace
extern "C" void GL_APIENTRY glLinkProgram(GLuint program) {
    gl<decltype(&glLinkProgram)>("glLinkProgram")(program);
    if (!commands())
        return;
    if (shaderProbe() && (!gl<decltype(&glIsProgram)>("glIsProgram")(program) ||
                          (state(GL_TRANSFORM_FEEDBACK_ACTIVE) &&
                           GLuint(state(GL_CURRENT_PROGRAM)) == program))) {
        // An invalid operation has no linker output to query or reflect.
        rejectShaderCall(89, program);
        return;
    }
    const auto info = gl<decltype(&glGetProgramiv)>("glGetProgramiv");
    GLint success = -1;
    info(program, GL_LINK_STATUS, &success);
    if (success == GL_TRUE) {
        Packet packet(89, program, noErrors, 2u, 0x44cu);
        if (!reflect(packet, program))
            event(0xffffffffu);
        return;
    }
    // A legal link can fail (e.g. contradictory explicit bindings). Carbon
    // stores the linker's diagnostic instead of reflecting an unlinked program.
    GLint capacity = 0;
    if (success == GL_FALSE)
        info(program, GL_INFO_LOG_LENGTH, &capacity);
    if (capacity <= 1 || capacity > (1 << 20)) {
        event(0xffffffffu);
        return;
    }
    std::vector<GLchar> log(capacity);
    GLsizei written = 0;
    gl<decltype(&glGetProgramInfoLog)>("glGetProgramInfoLog")(program, capacity, &written,
                                                              log.data());
    if (written != capacity - 1 || log[written] || std::memchr(log.data(), 0, written)) {
        event(0xffffffffu);
        return;
    }
    Packet packet(89, program, noErrors, 2u, 0x44du);
    packet.blob(log.data(), written);
    packet.append(0u);
}
// The debug sync probes use at most one live fence. Keep its address out of
// the recording and pair rejected commands with the application's glGetError.
static GLsync probeFence = nullptr;
static bool syncStateProbe() {
    const char *probe = commands() ? std::getenv("MTK_GLES_STATE_PROBE") : nullptr;
    return probe && !std::strcmp(probe, "get_synciv");
}
static void syncProbe(uint32_t op, uint64_t key, GLbitfield flags = 0, GLuint64 timeout = 0,
                      GLenum result = 0) {
    event(0x116u, op, key, flags, timeout, result);
    awaitingProbeError = true;
}
extern "C" GLsync GL_APIENTRY glFenceSync(GLenum condition, GLbitfield flags) {
    GLsync fence = gl<decltype(&glFenceSync)>("glFenceSync")(condition, flags);
    if (fragmentProbe() || syncStateProbe()) {
        if (!fence) syncProbe(0xaa, condition, flags);
        else if (!probeFence && condition == GL_SYNC_GPU_COMMANDS_COMPLETE && !flags) {
            probeFence = fence;
            Packet(0xaa, condition, flags, noErrors, token);
        } else event(0x105u);
    }
    return fence;
}
extern "C" void GL_APIENTRY glWaitSync(GLsync fence, GLbitfield flags, GLuint64 timeout) {
    gl<decltype(&glWaitSync)>("glWaitSync")(fence, flags, timeout);
    if (fragmentProbe()) {
        if (fence && fence != probeFence) event(0x105u);
        else syncProbe(0xf5, fence ? token : 0, flags, timeout);
    }
}
extern "C" GLenum GL_APIENTRY glClientWaitSync(GLsync fence, GLbitfield flags, GLuint64 timeout) {
    GLenum result = gl<decltype(&glClientWaitSync)>("glClientWaitSync")(fence, flags, timeout);
    if (fragmentProbe()) {
        if (fence && fence != probeFence) event(0x105u);
        else syncProbe(0x9a, fence ? token : 0, flags, timeout, result);
    }
    return result;
}
extern "C" void GL_APIENTRY glDeleteSync(GLsync fence) {
    gl<decltype(&glDeleteSync)>("glDeleteSync")(fence);
    if (!fragmentProbe() && !syncStateProbe()) return;
    if (fence && fence == probeFence) {
        Packet(0xa1, token, noErrors);
        probeFence = nullptr;
    } else if (uintptr_t(fence) <= 1) syncProbe(0xa1, uintptr_t(fence));
    else event(0x105u);
}
extern "C" GLuint GL_APIENTRY glCreateShaderProgramv(GLenum type, GLsizei count,
                                                      const GLchar *const *strings) {
    GLuint id = gl<decltype(&glCreateShaderProgramv)>("glCreateShaderProgramv")(type, count, strings);
    if (!commands())
        return id;
    GLint success = 0;
    if (id)
        gl<decltype(&glGetProgramiv)>("glGetProgramiv")(id, GL_LINK_STATUS, &success);
    Packet packet(0xfa, type, count);
    if (!success || !shaderStage(type) || !shaderSources(packet, count, strings, nullptr)) {
        event(0xffffffffu);
        return id;
    }
    packet.fields(noErrors, id, 2u, 0x44cu);
    if (!reflect(packet, id))
        event(0xffffffffu);
    return id;
}
extern "C" void GL_APIENTRY glBufferData(GLenum target, GLsizeiptr n, const void *data,
                                         GLenum usage) {
    gl<decltype(&glBufferData)>("glBufferData")(target, n, data, usage);
    if (!commands())
        return;
    if (!data && target == GL_ARRAY_BUFFER && n == -1 && usage == GL_STREAM_DRAW) {
        Packet(12, target, uint64_t(n), uint64_t(0), usage, uint64_t(1), uint32_t(GL_INVALID_VALUE));
        return;
    }
    if (n == 0 && !data) return;
    if ((!bufferTarget(target) && target != GL_COPY_READ_BUFFER && target != GL_COPY_WRITE_BUFFER) ||
        n <= 0 || size_t(n) > allocationLimit(target, data != nullptr)) {
        event(0xffffffffu);
        return;
    }
    Packet packet(12, target, uint64_t(n), data ? token : uint64_t(0));
    if (data)
        packet.blob(data, n);
    packet.fields(usage, noErrors);
}
extern "C" void *GL_APIENTRY glMapBufferRange(GLenum target, GLintptr offset, GLsizeiptr length,
                                              GLbitfield access) {
    void *ptr = gl<decltype(&glMapBufferRange)>("glMapBufferRange")(target, offset, length, access);
    if (ptr && target == GL_TRANSFORM_FEEDBACK_BUFFER && access == GL_MAP_READ_BIT &&
        offset >= 0 && length > 0)
        observeFeedback(offset, length, ptr);
    if (!bufferTarget(target) && !copyWriteMap(target, access)) {
        if (ptr)
            event(0xffffffffu);
        return ptr;
    }
    if (!ptr && target == GL_ARRAY_BUFFER && commands()) {
        // Derive the error without clearing the application's error flag.
        GLint bound = 0, capacity = 0, active = 0;
        gl<decltype(&glGetIntegerv)>("glGetIntegerv")(GL_ARRAY_BUFFER_BINDING, &bound);
        if (bound) {
            auto get = gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv");
            get(target, GL_BUFFER_SIZE, &capacity);
            get(target, GL_BUFFER_MAPPED, &active);
        }
        GLenum error = GL_NO_ERROR;
        if (offset < 0 || length < 0 || offset > capacity || length > capacity - offset ||
            access == 0x1001 || access == 0x1002)
            error = GL_INVALID_VALUE;
        else if (active || !length || access == GL_MAP_INVALIDATE_RANGE_BIT ||
                 access == (GL_MAP_READ_BIT | GL_MAP_INVALIDATE_RANGE_BIT) ||
                 access == (GL_MAP_READ_BIT | GL_MAP_INVALIDATE_BUFFER_BIT) ||
                 access == (GL_MAP_READ_BIT | GL_MAP_UNSYNCHRONIZED_BIT) ||
                 access == (GL_MAP_READ_BIT | GL_MAP_FLUSH_EXPLICIT_BIT))
            error = GL_INVALID_OPERATION;
        if (bound && error) {
            Packet(0xcf, target, int64_t(offset), int64_t(length), access, uint64_t(1), error,
                   uint64_t(0));
            return nullptr;
        }
    }
    const bool probe = stateMap(target);
    const bool readProbe = bufferRead(target);
    if ((probe || readProbe) && ptr) {
        const char *mode = std::getenv("MTK_GLES_BUFFER_UPLOAD");
        // Partial writes update an initialized buffer. Only the mapped bytes
        // are inputs at unmap, while the subsequent read covers the whole buffer.
        const bool rw = access == (GL_MAP_READ_BIT | GL_MAP_WRITE_BIT);
        const bool upload = mode && (access == GL_MAP_WRITE_BIT || rw) &&
            ((!std::strcmp(mode, rw ? "map_read_write" : "map_write") && offset == 0 && length == 1019) ||
             (!std::strcmp(mode, rw ? "map_read_write_partial" : "map_write_partial") &&
              offset == 17 && length == 501));
        GLint actual = -1;
        const auto query = gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv");
        query(target, GL_BUFFER_ACCESS_FLAGS, &actual);
        if (readProbe) {
            GLint start = -1, size = -1;
            query(target, GL_BUFFER_MAP_OFFSET, &start);
            query(target, GL_BUFFER_MAP_LENGTH, &size);
            if (start != offset || size != length)
                std::abort();
        }
        if (GLbitfield(actual) != access ||
            (probe && access == GL_MAP_READ_BIT && (offset || length != 16)) ||
            (readProbe && access != GL_MAP_READ_BIT && !upload))
            std::abort();
    }
    const bool flushable = bufferBinding(target) && target != GL_TEXTURE_BUFFER;
    const GLbitfield writeAccess = GL_MAP_WRITE_BIT | GL_MAP_INVALIDATE_RANGE_BIT |
                                   (flushable ? GL_MAP_FLUSH_EXPLICIT_BIT : 0) |
                                   GL_MAP_INVALIDATE_BUFFER_BIT | GL_MAP_UNSYNCHRONIZED_BIT;
    // Capture the initial range before the application modifies a read/write
    // mapping. Its replacement bytes are supplied separately at unmap.
    const bool readWrite = bufferBinding(target) && access == (GL_MAP_READ_BIT | GL_MAP_WRITE_BIT);
    const bool writing = ((access & GL_MAP_WRITE_BIT) && !(access & ~writeAccess)) || readWrite;
    if (!ptr || offset < 0 || length <= 0 || size_t(length) > maxBuffer ||
        (access != GL_MAP_READ_BIT && !writing) || mapped.address) {
        event(0xffffffffu);
        return ptr;
    }
    if ((probe || readProbe) && access == GL_MAP_READ_BIT && commands()) {
        static bool configuredMap = false;
        if (!configuredMap) {
            shot(false, 0, 0, true);
            configuredMap = true;
        }
    }
    GLuint flushBuffer = 0;
    if (((access & GL_MAP_FLUSH_EXPLICIT_BIT) || readWrite) && commands()) {
        flushBuffer = state(bufferBinding(target));
        if (!flushBuffer)
            event(0xffffffffu);
    }
    mapped = {target, ptr, size_t(length), access, flushBuffer};
    if (commands()) {
        Packet packet(0xcf, target, uint64_t(offset), uint64_t(length), access, noErrors, token);
        packet.blob(ptr, readWrite && target != GL_TEXTURE_BUFFER ? size_t(length) : 0);
    }
    // The negative subdata probe maps uninitialized storage only to provoke
    // GL_INVALID_OPERATION. Keep the bytes for an independent control check.
    if (const char *path = std::getenv("MTK_GLES_DEBUG_MAP"); path && *path &&
        ((target == GL_ARRAY_BUFFER && length == 5) ||
         ((target == GL_COPY_READ_BUFFER || target == GL_COPY_WRITE_BUFFER) && length == 4)) &&
        !offset && access == GL_MAP_READ_BIT && !graphics && !compute) {
        FILE *out = std::fopen(path, "ab");
        if (!out || std::fwrite(ptr, 1, length, out) != size_t(length) || std::fclose(out))
            std::abort();
        return ptr;
    }
    // Tessellation shaders can write their results directly to an SSBO.
    // Record the map call without embedding its output in the command stream.
    if (access == GL_MAP_READ_BIT && target == GL_SHADER_STORAGE_BUFFER) {
        setupTypedGraphics();
        resultBytes(ptr, length);
    } else if (access == GL_MAP_READ_BIT &&
               (probe || readProbe || (!graphics && target != GL_PIXEL_PACK_BUFFER &&
                                       target != GL_TRANSFORM_FEEDBACK_BUFFER))) {
        resultBytes(ptr, length);
    }
    return ptr;
}
extern "C" GLboolean GL_APIENTRY glUnmapBuffer(GLenum target) {
    if (target == GL_ARRAY_BUFFER && !mapped.address && commands()) {
        GLint bound = 0, active = 0;
        gl<decltype(&glGetIntegerv)>("glGetIntegerv")(GL_ARRAY_BUFFER_BINDING, &bound);
        if (bound)
            gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv")(
                target, GL_BUFFER_MAPPED, &active);
        GLboolean ok = gl<decltype(&glUnmapBuffer)>("glUnmapBuffer")(target);
        if (bound && !active && !ok)
            Packet(0x311, target, uint64_t(0), uint64_t(1), uint32_t(GL_INVALID_OPERATION), 0u);
        else
            event(0xffffffffu);
        return ok;
    }
    if (bufferTarget(target) || copyWriteMap(target, mapped.access)) {
        if (mapped.target != target || !mapped.address ||
            (mapped.flushBuffer && mapped.flushBuffer != GLuint(state(bufferBinding(target)))))
            event(0xffffffffu);
        else if (commands()) {
            Packet packet(0x311, target);
            // An explicit map commits only the ranges saved at each flush.
            bool write = (mapped.access & GL_MAP_WRITE_BIT) && !(mapped.access & GL_MAP_FLUSH_EXPLICIT_BIT);
            packet.blob(mapped.address, write ? mapped.length : 0);
            packet.fields(noErrors, 1u);
        }
        mapped = {};
    }
    GLboolean ok = gl<decltype(&glUnmapBuffer)>("glUnmapBuffer")(target);
    if (!ok)
        event(0xffffffffu);
    return ok;
}
static void beginCompute() {
    if (!compute && !graphics && commands())
        shot(false, 0, 0, true);
    compute = true;
}
extern "C" void GL_APIENTRY glDispatchComputeIndirect(GLintptr offset) {
    beginCompute();
    gl<decltype(&glDispatchComputeIndirect)>("glDispatchComputeIndirect")(offset);
    recordGL(0xfd, uint64_t(offset));
}
extern "C" void GL_APIENTRY glDispatchCompute(GLuint x, GLuint y, GLuint z) {
    beginCompute();
    gl<decltype(&glDispatchCompute)>("glDispatchCompute")(x, y, z);
    recordGL(0xfc, x, y, z);
}
constexpr GLenum halfFloatOes = 0x8D61; // GL_HALF_FLOAT_OES is distinct from GL_HALF_FLOAT.
// Packed types describe a whole texel, scalar types describe one component.
static constexpr int texelBytes(GLenum fmt, GLenum type) {
    if (type == halfFloatOes) {
        if (fmt != GL_ALPHA && fmt != GL_LUMINANCE && fmt != GL_LUMINANCE_ALPHA &&
            fmt != GL_RGB && fmt != GL_RGBA) return 0;
        type = GL_HALF_FLOAT; // Size calculation only. Keep the original token in the packet.
    }
    if (fmt == GL_STENCIL_INDEX) return type == GL_UNSIGNED_BYTE ? 1 : 0;
    if (fmt == GL_RG_INTEGER || fmt == GL_RGB_INTEGER) {
        const int channels = fmt == GL_RG_INTEGER ? 2 : 3;
        if (type == GL_BYTE || type == GL_UNSIGNED_BYTE) return channels;
        if (type == GL_SHORT || type == GL_UNSIGNED_SHORT) return 2 * channels;
        if (type == GL_INT || type == GL_UNSIGNED_INT) return 4 * channels;
        return 0;
    }
    int channels = fmt == GL_RGBA || fmt == GL_RGBA_INTEGER ? 4 :
                   fmt == GL_RGB ? 3 : fmt == GL_RG || fmt == GL_LUMINANCE_ALPHA ? 2 :
                   fmt == GL_RED || fmt == GL_RED_INTEGER || fmt == GL_DEPTH_COMPONENT ||
                   fmt == GL_ALPHA || fmt == GL_LUMINANCE ? 1 : 0;
    int bytes = type == GL_UNSIGNED_BYTE || type == GL_BYTE ? 1 :
                type == GL_HALF_FLOAT || type == GL_UNSIGNED_SHORT || type == GL_SHORT ? 2 :
                type == GL_FLOAT || type == GL_UNSIGNED_INT || type == GL_INT ? 4 : 0;
    int bpp = bytes * channels;
    if (type == GL_UNSIGNED_SHORT_5_6_5 && fmt == GL_RGB) bpp = 2;
    if (fmt == GL_RGB &&
        (type == GL_UNSIGNED_INT_10F_11F_11F_REV || type == GL_UNSIGNED_INT_5_9_9_9_REV))
        bpp = 4;
    if ((fmt == GL_RGBA || fmt == GL_RGBA_INTEGER) &&
        type == GL_UNSIGNED_INT_2_10_10_10_REV) bpp = 4;
    if (fmt == GL_RGBA &&
        (type == GL_UNSIGNED_SHORT_4_4_4_4 || type == GL_UNSIGNED_SHORT_5_5_5_1))
        bpp = 2;
    if (type == GL_UNSIGNED_INT_24_8 && fmt == GL_DEPTH_STENCIL) bpp = 4;
    if (type == GL_FLOAT_32_UNSIGNED_INT_24_8_REV && fmt == GL_DEPTH_STENCIL) bpp = 8;
    return bpp;
}
static_assert(texelBytes(GL_ALPHA, halfFloatOes) == 2);
static_assert(texelBytes(GL_LUMINANCE, halfFloatOes) == 2);
static_assert(texelBytes(GL_LUMINANCE_ALPHA, halfFloatOes) == 4);
static_assert(texelBytes(GL_RGB, halfFloatOes) == 6);
static_assert(texelBytes(GL_RGBA, halfFloatOes) == 8);
static_assert(texelBytes(GL_RGBA_INTEGER, halfFloatOes) == 0);
static_assert(texelBytes(GL_DEPTH_COMPONENT, halfFloatOes) == 0);
static_assert(texelBytes(GL_RED_INTEGER, GL_INT) == 4);
static_assert(texelBytes(GL_STENCIL_INDEX, GL_UNSIGNED_BYTE) == 1);
static_assert(texelBytes(GL_RG_INTEGER, GL_UNSIGNED_SHORT) == 4);
static_assert(texelBytes(GL_RG_INTEGER, GL_INT) == 8);
static_assert(texelBytes(GL_RGB_INTEGER, GL_BYTE) == 3);
static_assert(texelBytes(GL_RGB_INTEGER, GL_UNSIGNED_SHORT) == 6);
static_assert(texelBytes(GL_RGB_INTEGER, GL_INT) == 12);
static_assert(texelBytes(GL_RGB_INTEGER, GL_FLOAT) == 0);
static_assert(texelBytes(GL_RGB_INTEGER, GL_UNSIGNED_INT_2_10_10_10_REV) == 0);
static_assert(texelBytes(GL_RGBA_INTEGER, GL_SHORT) == 8);
static_assert(texelBytes(GL_RGBA_INTEGER, GL_UNSIGNED_INT_2_10_10_10_REV) == 4);
static_assert(texelBytes(GL_RGBA, GL_BYTE) == 4);
static_assert(texelBytes(GL_RGB, GL_UNSIGNED_INT_10F_11F_11F_REV) == 4);
static_assert(texelBytes(GL_RGB, GL_UNSIGNED_INT_5_9_9_9_REV) == 4);
static_assert(texelBytes(GL_RGBA, GL_UNSIGNED_INT_2_10_10_10_REV) == 4);
static_assert(texelBytes(GL_RED, GL_UNSIGNED_INT_2_10_10_10_REV) == 0);

// Only dereference client memory for formats with a known transfer size.
// Include unpack alignment between rows, not after the last row.
static size_t pixelBytes(GLsizei w, GLsizei h, GLenum fmt, GLenum type, GLsizei depth = 1) {
    if (w < 1 || h < 1 || depth < 1 || w > 8192 || h > 8192 || depth > 2048)
        return 0;
    const int bpp = texelBytes(fmt, type);
    if (!bpp) return 0;
    GLint align = 0;
    gl<decltype(&glGetIntegerv)>("glGetIntegerv")(GL_UNPACK_ALIGNMENT, &align);
    if (align != 1 && align != 2 && align != 4 && align != 8) return 0;
    size_t row = w * bpp, stride = (row + align - 1) & ~size_t(align - 1);
    // At default UNPACK_IMAGE_HEIGHT, the next layer starts on a row boundary.
    size_t total = (size_t(h) * depth - 1) * stride + row;
    return total <= maxBuffer ? total : 0;
}
namespace {

// Preserve the application's error flag. Classify only rejected transfers
// whose arguments or current texture / unpack state establish the failure.
GLenum image2DError(GLenum target, GLint level, GLint internal, GLint x, GLint y,
                    GLsizei w, GLsizei h, GLint border, GLenum fmt, GLenum type,
                    bool sub, bool unpack, const void *data) {
    const bool cube = target >= GL_TEXTURE_CUBE_MAP_POSITIVE_X &&
                      target <= GL_TEXTURE_CUBE_MAP_NEGATIVE_Z;
    if (!target || !type || fmt == GL_TRIANGLES) return GL_INVALID_ENUM;
    if (!cube && target != GL_TEXTURE_2D) return GL_NO_ERROR;
    const GLint limit = state(cube ? GL_MAX_CUBE_MAP_TEXTURE_SIZE : GL_MAX_TEXTURE_SIZE);
    if (level < 0 || level >= 31 || !(limit >> level) || w < 0 || h < 0 ||
        x < 0 || y < 0 || border || (!sub && (w > (limit >> level) ||
        h > (limit >> level) || (cube && w != h)))) return GL_INVALID_VALUE;
    // GLES 3 core supports sized R11F_G11F_B10F, DEPTH_COMPONENT32F and
    // SRGB8, but these FBO probes use distinct extension formats.
    if (!sub && !unpack && !data) {
        const char *extension = nullptr;
        GLenum error = GL_INVALID_OPERATION;
        if (internal == GL_RGB && fmt == GL_RGB && type == GL_UNSIGNED_INT_10F_11F_11F_REV)
            extension = "GL_NV_packed_float";
        else if (internal == 0x81A7 && fmt == GL_DEPTH_COMPONENT && type == GL_UNSIGNED_INT)
            extension = "GL_OES_depth32";
        else if ((fmt == 0x8C40 || fmt == 0x8C42) && internal == GLint(fmt) && type == GL_UNSIGNED_BYTE) {
            extension = "GL_EXT_sRGB";
            error = GL_INVALID_ENUM;
        }
        if (extension) {
            const auto get = gl<decltype(&glGetString)>("glGetString");
            const auto *version = reinterpret_cast<const char *>(get(GL_VERSION));
            const auto *ext = reinterpret_cast<const char *>(get(GL_EXTENSIONS));
            // GL_EXT_sRGB_write_control does not imply GL_EXT_sRGB.
            if (version && std::strstr(version, "OpenGL ES 3.") && ext &&
                (std::string(" ") + ext + " ").find(std::string(" ") + extension + " ") == std::string::npos)
                return error;
        }
    }
    if ((fmt == GL_RGBA && type == GL_UNSIGNED_SHORT_5_6_5) ||
        (fmt == GL_RGB && (type == GL_UNSIGNED_SHORT_4_4_4_4 ||
                            type == GL_UNSIGNED_SHORT_5_5_5_1 ||
                            type == GL_UNSIGNED_INT_2_10_10_10_REV)) ||
        (internal == GL_RGB && fmt == GL_RGBA) ||
        (internal == GL_RGBA32UI && fmt == GL_RGBA_INTEGER && type == GL_INT))
        return GL_INVALID_OPERATION;
    if (sub && !unpack && !data && target == GL_TEXTURE_2D) {
        const auto *version = reinterpret_cast<const char *>(
            gl<decltype(&glGetString)>("glGetString")(GL_VERSION));
        if (version && (std::strstr(version, "OpenGL ES 3.1") ||
                        std::strstr(version, "OpenGL ES 3.2"))) {
            auto query = gl<decltype(&glGetTexLevelParameteriv)>("glGetTexLevelParameteriv");
            GLint width = 0, height = 0, format = 0;
            query(target, level, GL_TEXTURE_WIDTH, &width);
            query(target, level, GL_TEXTURE_HEIGHT, &height);
            query(target, level, GL_TEXTURE_INTERNAL_FORMAT, &format);
            if ((format == GL_RGBA || format == GL_RGBA8) &&
                (fmt == GL_RGBA_INTEGER || (fmt == GL_RGB && type == GL_FLOAT)))
                return GL_INVALID_OPERATION;
            if (width && height && (int64_t(x) + w > width || int64_t(y) + h > height))
                return GL_INVALID_VALUE;
        }
    }
    if (unpack) {
        GLint capacity = 0, active = 0;
        auto get = gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv");
        get(GL_PIXEL_UNPACK_BUFFER, GL_BUFFER_SIZE, &capacity);
        get(GL_PIXEL_UNPACK_BUFFER, GL_BUFFER_MAPPED, &active);
        const size_t bytes = pixelBytes(w, h, fmt, type);
        const uintptr_t offset = uintptr_t(data);
        if (active || ((type == GL_UNSIGNED_SHORT_4_4_4_4 ||
                        type == GL_UNSIGNED_SHORT_5_5_5_1) && offset % 2) ||
            (bytes && !state(GL_UNPACK_ROW_LENGTH) &&
             (offset > size_t(capacity) || bytes > size_t(capacity) - offset)))
            return GL_INVALID_OPERATION;
    }
    return GL_NO_ERROR;
}

// An offset into a bound PBO is not a client pointer. For rejected client
// uploads, only a null pointer has a known (empty) payload.
template <class... Args>
bool recordUnpack2D(unsigned op, GLenum error, bool unpack, const void *data, Args... args) {
    if (!error && !unpack) return false;
    if (!unpack && data) {
        event(0xffffffffu);
        return true;
    }
    Packet rec(op, args..., uint64_t(data));
    if (data) rec.append(uint64_t(0));
    rec.append(uint64_t(error != GL_NO_ERROR));
    if (error) rec.append(error);
    return true;
}
} // namespace

extern "C" void GL_APIENTRY glTexSubImage2D(GLenum target, GLint level, GLint x, GLint y, GLsizei w,
                                            GLsizei h, GLenum fmt, GLenum type, const void *data) {
    gl<decltype(&glTexSubImage2D)>("glTexSubImage2D")(target, level, x, y, w, h, fmt, type, data);
    if (!commands())
        return;
    const bool unpack = state(GL_PIXEL_UNPACK_BUFFER_BINDING) != 0;
    const GLenum error = image2DError(target, level, 0, x, y, w, h, 0, fmt, type,
                                      true, unpack, data);
    if (recordUnpack2D(0x6e, error, unpack, data, target, level, x, y, w, h, fmt, type))
        return;
    const auto size = pixelBytes(w, h, fmt, type);
    if (!size || !data) {
        event(0xffffffffu);
        return;
    }
    auto get = gl<decltype(&glGetIntegerv)>("glGetIntegerv");
    for (GLenum key : {GL_PIXEL_UNPACK_BUFFER_BINDING, GL_UNPACK_ROW_LENGTH, GL_UNPACK_SKIP_ROWS,
                       GL_UNPACK_SKIP_PIXELS}) {
        GLint value = 0;
        get(key, &value);
        if (value) {
            event(0xffffffffu);
            return;
        }
    }
    Packet packet(0x6e, target, level, x, y, w, h, fmt, type, token);
    packet.blob(data, size);
    packet.append(noErrors);
}

static bool uniformProbe() {
    return commands() && std::getenv("MTK_GLES_UNIFORM_PROBE");
}
// Capture the real program binding. Location -1 is a no-op with a program,
// but can still raise INVALID_OPERATION without one. Defer the result until
// the application queries it, without clearing the driver's error flag.
static void beginUniformProbe() {
    event(0x113u, state(GL_CURRENT_PROGRAM));
    awaitingProbeError = true;
}
template <class... Args> static void recordUniform(unsigned code, Args... args) {
    if (uniformProbe())
        beginUniformProbe();
    recordGL(code, args...);
}

// Vector and matrix payloads store the number of scalar elements, so a count
// of six mat3x4 uniforms contributes 72 floats to the wire packet.
static void uniformArray(uint32_t code, GLint location, GLsizei count, const void *data,
                         unsigned components, int transpose = -1, const GLuint *program = nullptr) {
    if (!commands())
        return;
    if (!program && uniformProbe()) {
        if ((count != 1 && count != 2) || !data || transpose > 0) {
            event(0x105u);
            return;
        }
        beginUniformProbe();
    } else if (!count || location == -1)
        return;
    if (!data || count < 0 || unsigned(count) > 65536 / components || transpose > 1) {
        event(0xffffffffu);
        return;
    }
    Packet packet(code);
    if (program)
        packet.append(*program);
    packet.fields(location, count);
    if (transpose >= 0)
        packet.append(uint32_t(transpose));
    packet.append(token);
    packet.blob(data, size_t(components) * count, 4);
    packet.append(noErrors);
}
#define GL_EVENT(name, decl, args, code)                                                           \
    extern "C" void GL_APIENTRY name decl {                                                        \
        static auto fn = gl<decltype(&name)>(#name);                                               \
        fn args;                                                                                   \
        code;                                                                                      \
    }
// A client-side array lives only until the draw returns. Query the actual VAO
// to distinguish host pointers from offsets into GPU buffers. Draw packets
// include only enabled host data, with indices reconstructed for indexed draws.
namespace {
GLint state(GLenum key) {
    GLint value = 0;
    gl<decltype(&glGetIntegerv)>("glGetIntegerv")(key, &value);
    return value;
}
// Immutable textures define the whole mip chain in one call, without any
// glTexImage2D calls. Keep the shared object so pre-existing FBO attachments
// observe its storage as well. Query the bound object without rebinding it.
bool trackStorage2D(GLenum target, GLsizei levels, GLsizei w, GLsizei h) {
    const GLuint id = state(target == GL_TEXTURE_2D_ARRAY ? GL_TEXTURE_BINDING_2D_ARRAY
                                                          : GL_TEXTURE_BINDING_2D);
    if (!id || levels < 1 || levels > 15 || w < 1 || h < 1 || w > 8192 || h > 8192 ||
        (w >> (levels - 1) == 0 && h >> (levels - 1) == 0))
        return false;
    const auto *version = reinterpret_cast<const char *>(
        gl<decltype(&glGetString)>("glGetString")(GL_VERSION));
    if (version && std::strstr(version, "OpenGL ES 3.")) {
        GLint allocated = 0;
        gl<decltype(&glGetTexParameteriv)>("glGetTexParameteriv")(
            target, GL_TEXTURE_IMMUTABLE_LEVELS, &allocated);
        if (allocated != levels)
            return false;
    }
    // GLES 3.1 added individual mip queries. Earlier versions define each
    // following dimension by integer division, clamped to one texel.
    Levels2D sizes;
    for (GLint level = 0; level < levels; ++level) {
        if (version && (std::strstr(version, "OpenGL ES 3.1") ||
                        std::strstr(version, "OpenGL ES 3.2"))) {
            auto query = gl<decltype(&glGetTexLevelParameteriv)>("glGetTexLevelParameteriv");
            GLint width = 0, height = 0;
            query(target, level, GL_TEXTURE_WIDTH, &width);
            query(target, level, GL_TEXTURE_HEIGHT, &height);
            if (width != w || height != h)
                return false;
        }
        sizes[level] = {w, h};
        if (w > 1) w /= 2;
        if (h > 1) h /= 2;
    }
    texture2D(id)->swap(sizes);
    return true;
}
// Width of one attribute, independent of the application's array stride.
// Packed 2_10_10_10 is a single word and is only valid for the float path.
constexpr size_t attributeBytes(GLint components, GLenum type, bool integer = false) {
    if (components < 1 || components > 4) return 0;
    switch (type) {
    case GL_BYTE:
    case GL_UNSIGNED_BYTE: return components;
    case GL_SHORT:
    case GL_UNSIGNED_SHORT: return 2 * components;
    case GL_INT:
    case GL_UNSIGNED_INT: return 4 * components;
    case GL_HALF_FLOAT: return integer ? 0 : 2 * components;
    case GL_FLOAT:
    case GL_FIXED: return integer ? 0 : 4 * components;
    case GL_INT_2_10_10_10_REV:
    case GL_UNSIGNED_INT_2_10_10_10_REV: return !integer && components == 4 ? 4 : 0;
    default: return 0;
    }
}
static_assert(attributeBytes(4, GL_INT_2_10_10_10_REV) == 4);
static_assert(attributeBytes(4, GL_UNSIGNED_INT_2_10_10_10_REV) == 4);
static_assert(attributeBytes(3, GL_INT_2_10_10_10_REV) == 0);
static_assert(attributeBytes(4, GL_UNSIGNED_INT_2_10_10_10_REV, true) == 0);
static_assert(attributeBytes(4, GL_UNSIGNED_INT, true) == 16);

struct IndexRange {
    GLuint start, end;
};
// A draw can reference more than 65536 elements even with 16-bit indices.
// Bound the element count separately from the byte span of each client array.
constexpr GLsizei maxDrawCount = 1000000;
bool clientArrays(std::vector<GLuint> &clients) {
    auto get = gl<decltype(&glGetVertexAttribiv)>("glGetVertexAttribiv");
    int limit = state(GL_MAX_VERTEX_ATTRIBS);
    if (limit < 1 || limit > 64)
        return false;
    for (GLint i = 0; i < limit; ++i) {
        GLint enabled = 0, buffer = 0;
        get(i, GL_VERTEX_ATTRIB_ARRAY_ENABLED, &enabled);
        if (!enabled)
            continue;
        get(i, GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING, &buffer);
        if (!buffer)
            clients.push_back(i);
    }
    return true;
}
bool appendClients(Packet &packet, GLint first, GLsizei count, const GLubyte *indices = nullptr,
                   unsigned indexSize = 1, bool buffered = false,
                   const IndexRange *range = nullptr, int instances = -1, GLint baseVertex = 0) {
    std::vector<GLuint> clients;
    if (!clientArrays(clients))
        return false;
    packet.append(uint64_t(clients.size()));
    if (clients.empty())
        return true;
    // A nonzero base changes the set of client vertex addresses to fetch.
    // Client indices with buffer-backed attributes need no client vertices.
    if (baseVertex || first < 0 || count < 1 || count > maxDrawCount ||
        (indexSize != 1 && indexSize != 2 && indexSize != 4))
        return false;
    const auto *version = gl<decltype(&glGetString)>("glGetString")(GL_VERSION);
    const bool es3 = version && std::strstr(reinterpret_cast<const char *>(version), "OpenGL ES 3.");
    // A plain draw still fetches instance zero for every nonzero divisor.
    // The -1 sentinel selects a non-instanced opcode, not a negative span.
    const int instanceCount = instances < 0 ? 1 : instances;
    // With an element buffer and client vertex arrays, indices is an offset.
    // Fetch the real index span after the draw before walking host addresses.
    std::vector<GLubyte> indexCopy;
    if (buffered) {
        if (!es3)
            return false;
        indexCopy.resize(size_t(count) * indexSize);
        auto map = gl<decltype(&glMapBufferRange)>("glMapBufferRange");
        void *ptr = map(GL_ELEMENT_ARRAY_BUFFER, GLintptr(indices), indexCopy.size(), GL_MAP_READ_BIT);
        if (!ptr)
            return false;
        std::memcpy(indexCopy.data(), ptr, indexCopy.size());
        if (!gl<decltype(&glUnmapBuffer)>("glUnmapBuffer")(GL_ELEMENT_ARRAY_BUFFER))
            return false;
        indices = indexCopy.data();
    }
    const bool restart = indices && es3 &&
                         gl<decltype(&glIsEnabled)>("glIsEnabled")(GL_PRIMITIVE_RESTART_FIXED_INDEX);
    const uint32_t restartIndex = UINT32_MAX >> (8 * (4 - indexSize));
    constexpr size_t maxSpan = 16u << 20;
    auto get = gl<decltype(&glGetVertexAttribiv)>("glGetVertexAttribiv");
    auto pointer = gl<decltype(&glGetVertexAttribPointerv)>("glGetVertexAttribPointerv");
    for (GLuint i : clients) {
        GLint components = 0, kind = 0, stride = 0;
        get(i, GL_VERTEX_ATTRIB_ARRAY_SIZE, &components);
        get(i, GL_VERTEX_ATTRIB_ARRAY_TYPE, &kind);
        get(i, GL_VERTEX_ATTRIB_ARRAY_STRIDE, &stride);
        void *base = nullptr;
        pointer(i, GL_VERTEX_ATTRIB_ARRAY_POINTER, &base);
        const size_t width = attributeBytes(components, kind);
        if (!base || !width || stride < 0 || stride > 4096)
            return false;
        const size_t step = stride ? size_t(stride) : width;
        GLint divisor = 0;
        if (es3 || instances > 0)
            get(i, GL_VERTEX_ATTRIB_ARRAY_DIVISOR, &divisor);
        if (divisor < 0)
            return false;
        // The declared index range applies only to per-vertex attributes.
        const bool ranged = range && !divisor;
        const size_t begin = ranged ? range->start : 0;
        const size_t origin = divisor ? 0 : size_t(first);
        // Client attributes are tightly packed on the wire. Both the skip
        // and the stored extent use element width, not the application stride.
        packet.fields(i, uint64_t(origin + begin) * width);
        std::vector<GLubyte> vertices;
        if (ranged) {
            // PowerVR sizes client arrays by the declared index range. Fill
            // holes with zeros and only fetch vertices actually referenced.
            if (range->end >= maxSpan / width)
                return false;
            vertices.resize((size_t(range->end) - begin + 1) * width);
        }
        const int used = divisor ? (instanceCount - 1) / divisor + 1 : count;
        for (int k = 0; k < used; ++k) {
            uint32_t key = k;
            if (indices && !divisor) {
                key = 0;
                std::memcpy(&key, indices + size_t(k) * indexSize, indexSize);
                if (restart && key == restartIndex)
                    continue;
            }
            if ((ranged && (key < range->start || key > range->end)) ||
                origin + key > (maxSpan - width) / step || key >= maxSpan / width)
                return false;
            const size_t offset = (origin + key) * step;
            if (uintptr_t(base) > UINTPTR_MAX - offset - width)
                return false;
            const size_t end = (size_t(key) - begin + 1) * width;
            if (end > vertices.size())
                vertices.resize(end);
            std::memcpy(vertices.data() + end - width,
                        static_cast<const GLubyte *>(base) + offset, width);
        }
        packet.blob(vertices.data(), vertices.size());
    }
    return true;
}
bool supportedDrawMode(GLenum mode) {
    return mode <= GL_TRIANGLE_FAN || mode == GL_PATCHES ||
           (mode >= GL_LINES_ADJACENCY && mode <= GL_TRIANGLE_STRIP_ADJACENCY);
}
// Negative draws can supply a single client index even with a count of 11.
// Record the arguments and the application's own error, never the pointed-to
// bytes. An instance count of -1 must stay distinct from a non-instanced call.
void vertexDrawProbe(uint32_t op, GLenum mode, GLsizei count, GLenum type, int instances,
                     GLint base, GLint first, const IndexRange *range) {
    std::vector<GLuint> clients;
    if (awaitingProbeError || !clientArrays(clients) || !clients.empty()) {
        event(0x105u);
        return;
    }
    const bool fbo = state(GL_DRAW_FRAMEBUFFER_BINDING) != 0;
    if (fbo && gl<decltype(&glCheckFramebufferStatus)>("glCheckFramebufferStatus")(
                   GL_DRAW_FRAMEBUFFER) != GL_FRAMEBUFFER_INCOMPLETE_MISSING_ATTACHMENT) {
        event(0x105u);
        return;
    }
    event(0x119u, op, mode, count, type, instances, base, first, range ? range->start : 0u,
          range ? range->end : 1u, uint32_t(fbo));
    awaitingProbeError = true;
}
void drawArrays(GLenum mode, GLint first, GLsizei count,
                std::optional<GLsizei> instanceCount = std::nullopt) {
    if (vertexProbe(VertexProbe::Draw)) {
        vertexDrawProbe(instanceCount ? 0xa4 : 40, mode, count, 0, instanceCount.value_or(1),
                        0, first, nullptr);
        return;
    }
    const int instances = instanceCount.value_or(-1);
    if (instanceCount && instances < 0) {
        event(0x105u);
        return;
    }
    dirty = true;
    if (!commands())
        return;
    const bool probe = std::getenv("MTK_GLES_GEOMETRY_PROBE");
    // Preserve zero-work calls so that draw indices stay stable for trimming.
    if (!probe && (!count || !instances)) {
        Packet packet(instances < 0 ? 40 : 0xa4, mode, first, count);
        if (instances >= 0) packet.append(instances);
        packet.fields(uint64_t(0), noErrors);
        return;
    }
    if (!graphics || !supportedDrawMode(mode) || first < 0 || first > maxDrawCount || count < 1 ||
        count > maxDrawCount - first) {
        event(0x105u);
        return;
    }
    if (probe) {
        // A rejected draw must never dereference client arrays.
        std::vector<GLuint> clients;
        if (instances != -1 || mode == GL_PATCHES || !clientArrays(clients) || !clients.empty()) {
            event(0x105u);
            return;
        }
        event(0x10eu, mode, first, count, uint64_t(0));
        awaitingProbeError = true;
        return;
    }
    Packet packet(instances < 0 ? 40 : 0xa4, mode, first, count);
    if (instances >= 0) packet.append(instances);
    if (!appendClients(packet, first, count, nullptr, 1, false, nullptr, instances))
        event(0x105u);
    packet.append(noErrors);
}
void drawElements(GLenum mode, GLsizei count, GLenum type, const void *p, bool useBase = false,
                  GLint base = 0, std::optional<GLsizei> instanceCount = std::nullopt,
                  const IndexRange *range = nullptr) {
    if (vertexProbe(VertexProbe::Draw)) {
        if (!p || state(GL_ELEMENT_ARRAY_BUFFER_BINDING)) {
            event(0x105u);
            return;
        }
        const uint32_t op = useBase ? (range ? 0x30b : instanceCount ? 0x30a : 0x309)
                                    : (range ? 0xa7 : instanceCount ? 0xa6 : 41);
        vertexDrawProbe(op, mode, count, type, instanceCount.value_or(1), base, 0, range);
        return;
    }
    const int instances = instanceCount.value_or(-1);
    if (instanceCount && instances < 0) {
        event(0x105u);
        return;
    }
    dirty = true;
    if (!commands())
        return;
    bool buffer = state(GL_ELEMENT_ARRAY_BUFFER_BINDING) != 0;
    const bool empty = !count || !instances;
    if (!graphics || !supportedDrawMode(mode) || count < 0 || count > maxDrawCount ||
        (range && range->start > range->end) ||
        (type != GL_UNSIGNED_BYTE && type != GL_UNSIGNED_SHORT && type != GL_UNSIGNED_INT) ||
        (!empty && !buffer && !p)) {
        event(0x105u);
        return;
    }
    const unsigned unit = type == GL_UNSIGNED_BYTE ? 1 : type == GL_UNSIGNED_SHORT ? 2 : 4;
    const size_t bytes = size_t(count) * unit;
    if (!empty && buffer) {
        GLint size = 0;
        gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv")(GL_ELEMENT_ARRAY_BUFFER,
                                                                        GL_BUFFER_SIZE, &size);
        if (size < 0 || uint64_t(p) > unsigned(size) || bytes > unsigned(size) - uint64_t(p)) {
            event(0x105u);
            return;
        }
    } else if (!empty && uintptr_t(p) > UINTPTR_MAX - bytes) {
        event(0x105u);
        return;
    }
    // The 0.17 player loses the packet boundary on its own instanced OES
    // draws. Its core alias has the same arguments and replays correctly.
    const uint32_t opcode = useBase ? (range ? 0x30b : instances >= 0 ? 0x146 : 0x309)
                                    : (range ? 0xa7 : instances >= 0 ? 0xa6 : 41);
    Packet packet(opcode, mode);
    if (range)
        packet.fields(range->start, range->end);
    const uint64_t address = buffer ? uint64_t(p) : p ? token : 0;
    packet.fields(count, type, address);
    if (address)
        packet.blob(p, buffer || empty ? 0 : bytes);
    if (instances >= 0) packet.append(instances);
    if (useBase)
        packet.append(base);
    // Retain empty calls for draw numbering without touching application data.
    if (empty)
        packet.append(uint64_t(0));
    else if (!appendClients(packet, 0, count, static_cast<const GLubyte *>(p), unit, buffer,
                            range, instances, base))
        event(0x105u);
    packet.append(noErrors);
}
void drawRangeElements(GLenum mode, GLuint start, GLuint end, GLsizei count, GLenum type,
                       const void *indices, bool useBase = false, GLint base = 0) {
    const IndexRange range{start, end};
    drawElements(mode, count, type, indices, useBase, base, std::nullopt, &range);
}
void recordAttribFormat(uint32_t op, GLuint i, GLint size, GLenum type, GLboolean norm,
                        GLuint offset, bool client = false) {
    // Capture only nullness. The rejected client array is never inspected.
    event(0x118u, op, i, size, type, uint32_t(norm), offset, uint32_t(client),
          uint32_t(state(GL_VERTEX_ARRAY_BINDING) != 0), state(GL_MAX_VERTEX_ATTRIBS),
          state(GL_MAX_VERTEX_ATTRIB_RELATIVE_OFFSET));
    awaitingProbeError = true;
}
void attribPointer(GLuint i, GLint size, GLenum type, GLboolean norm, GLsizei stride,
                   const void *data, bool integer = false) {
    if (!commands())
        return;
    bool buffer = state(GL_ARRAY_BUFFER_BINDING) != 0;
    // Skip dEQP's glVertexAttribPointer(..., GL_FLOAT, GL_FALSE, 0, nullptr) resets.
    if (vertexProbe(VertexProbe::Attributes) && !buffer && (integer || norm)) {
        recordAttribFormat(integer ? 0xf4 : 0x8c, i, size, type, norm, stride, data != nullptr);
        return;
    }
    if (!data && !buffer)
        return;
    if (!attributeBytes(size, type, integer) || stride < 0 || stride > 4096 || i >= 32) {
        event(0x105u);
        return;
    }
    if (integer)
        recordGL(0xf4, i, size, type, stride, buffer ? uint64_t(data) : token);
    else
        recordGL(0x8c, i, size, type, uint32_t(norm), stride, buffer ? uint64_t(data) : token);
}
void drawIndirect(GLenum mode, GLenum type, const void *offset, bool indexed) {
    dirty = true;
    if (!commands())
        return;
    if (std::getenv("MTK_GLES_INDIRECT_PROBE")) {
        // A negative probe may deliberately use an invalid offset or client
        // pointer. Never map the command or follow client data. Preserve the
        // application's own error query and enough state to verify rejection.
        if (!graphics || awaitingProbeError || !state(GL_CURRENT_PROGRAM) ||
            (indexed && !state(GL_ELEMENT_ARRAY_BUFFER_BINDING))) {
            event(0x105u);
            return;
        }
        const bool bound = state(GL_DRAW_INDIRECT_BUFFER_BINDING) != 0;
        GLint size = 0;
        if (bound)
            gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv")(
                GL_DRAW_INDIRECT_BUFFER, GL_BUFFER_SIZE, &size);
        const uint64_t address = bound ? uint64_t(offset) : offset ? token : 0;
        event(0x111u, indexed ? 0xffu : 0xfeu, mode, type, address,
              uint32_t(bound), uint32_t(state(GL_VERTEX_ARRAY_BINDING) != 0), size);
        awaitingProbeError = true;
        return;
    }
    if (!graphics || !supportedDrawMode(mode) || uint64_t(offset) % 4 ||
        !state(GL_DRAW_INDIRECT_BUFFER_BINDING) ||
        (indexed &&
         (!state(GL_ELEMENT_ARRAY_BUFFER_BINDING) ||
          (type != GL_UNSIGNED_BYTE && type != GL_UNSIGNED_SHORT && type != GL_UNSIGNED_INT)))) {
        event(0x105u);
        return;
    }
    GLint size = 0;
    gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv")(GL_DRAW_INDIRECT_BUFFER,
                                                                    GL_BUFFER_SIZE, &size);
    if (size < 0 || uint64_t(offset) > unsigned(size) ||
        uint64_t(offset) + (indexed ? 20 : 16) > unsigned(size)) {
        event(0x105u);
        return;
    }
    if (indexed)
        recordGL(0xff, mode, type, uint64_t(offset));
    else
        recordGL(0xfe, mode, uint64_t(offset));
}
bool cap(GLenum x) {
    constexpr GLenum framebufferSrgbExt = 0x8DB9;
    return x == GL_SCISSOR_TEST || x == GL_DITHER || x == GL_DEPTH_TEST || x == GL_STENCIL_TEST ||
           x == GL_RASTERIZER_DISCARD || x == GL_PRIMITIVE_RESTART_FIXED_INDEX ||
           x == framebufferSrgbExt || x == GL_BLEND || x == GL_CULL_FACE || x == GL_POLYGON_OFFSET_FILL ||
           x == GL_SAMPLE_COVERAGE || x == GL_SAMPLE_ALPHA_TO_COVERAGE || x == GL_SAMPLE_SHADING;
}
} // namespace

GL_EVENT(glDrawArrays, (GLenum mode, GLint first, GLsizei n), (mode, first, n),
         drawArrays(mode, first, n))
GL_EVENT(glDrawElements, (GLenum mode, GLsizei n, GLenum type, const void *p), (mode, n, type, p),
         drawElements(mode, n, type, p))
GL_EVENT(glDrawArraysIndirect, (GLenum mode, const void *p), (mode, p), drawIndirect(mode, 0, p, false))
GL_EVENT(glDrawElementsIndirect, (GLenum mode, GLenum type, const void *p), (mode, type, p),
         drawIndirect(mode, type, p, true))
#define BASE_VERTEX(name)                                                                          \
    GL_EVENT(name, (GLenum m, GLsizei n, GLenum t, const void *p, GLint b), (m, n, t, p, b),       \
             drawElements(m, n, t, p, true, b))
BASE_VERTEX(glDrawElementsBaseVertex)
BASE_VERTEX(glDrawElementsBaseVertexOES)
BASE_VERTEX(glDrawElementsBaseVertexEXT)
#undef BASE_VERTEX
#define INSTANCED_BASE_VERTEX(name)                                                              \
    GL_EVENT(name, (GLenum m, GLsizei n, GLenum t, const void *p, GLsizei instances, GLint b),   \
             (m, n, t, p, instances, b), drawElements(m, n, t, p, true, b, instances))
INSTANCED_BASE_VERTEX(glDrawElementsInstancedBaseVertex)
INSTANCED_BASE_VERTEX(glDrawElementsInstancedBaseVertexOES)
INSTANCED_BASE_VERTEX(glDrawElementsInstancedBaseVertexEXT)
#undef INSTANCED_BASE_VERTEX
#define RANGE_BASE_VERTEX(name)                                                                  \
    GL_EVENT(name, (GLenum m, GLuint lo, GLuint hi, GLsizei n, GLenum t, const void *p, GLint b),\
             (m, lo, hi, n, t, p, b), drawRangeElements(m, lo, hi, n, t, p, true, b))
RANGE_BASE_VERTEX(glDrawRangeElementsBaseVertex)
RANGE_BASE_VERTEX(glDrawRangeElementsBaseVertexOES)
RANGE_BASE_VERTEX(glDrawRangeElementsBaseVertexEXT)
#undef RANGE_BASE_VERTEX
GL_EVENT(glDrawArraysInstanced, (GLenum mode, GLint first, GLsizei n, GLsizei count),
         (mode, first, n, count), drawArrays(mode, first, n, count))
GL_EVENT(glDrawElementsInstanced,
         (GLenum mode, GLsizei n, GLenum type, const void *p, GLsizei count),
         (mode, n, type, p, count), drawElements(mode, n, type, p, false, 0, count))
GL_EVENT(glDrawRangeElements,
         (GLenum mode, GLuint start, GLuint end, GLsizei n, GLenum type, const void *p),
         (mode, start, end, n, type, p), drawRangeElements(mode, start, end, n, type, p))
extern "C" void GL_APIENTRY glCopyBufferSubData(GLenum src, GLenum dst, GLintptr from,
                                                 GLintptr to, GLsizeiptr n) {
    gl<decltype(&glCopyBufferSubData)>("glCopyBufferSubData")(src, dst, from, to, n);
    if (!commands()) return;
    const GLenum readBinding = bufferBinding(src), writeBinding = bufferBinding(dst);
    if (!readBinding || !writeBinding) {
        event(0xffffffffu);
        return;
    }
    Packet record(0x9d, src, dst, int64_t(from), int64_t(to), int64_t(n));
    const GLint a = state(readBinding), b = state(writeBinding);
    GLint readMapped = 0, writeMapped = 0;
    if (a && b && mapped.address) {
        auto query = gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv");
        query(src, GL_BUFFER_MAPPED, &readMapped);
        query(dst, GL_BUFFER_MAPPED, &writeMapped);
    }
    if (!a || !b || readMapped || writeMapped) {
        record.fields(uint64_t(1), uint32_t(GL_INVALID_OPERATION));
        return;
    }
    auto get = gl<decltype(&glGetBufferParameteri64v)>("glGetBufferParameteri64v");
    GLint64 r = 0;
    GLint64 w = 0;
    get(src, GL_BUFFER_SIZE, &r);
    get(dst, GL_BUFFER_SIZE, &w);
    if (from < 0 || to < 0 || n < 0 || from > r || to > w || n > r - from || n > w - to ||
        (a == b && from < to + n && to < from + n))
        record.fields(uint64_t(1), uint32_t(GL_INVALID_VALUE));
    else
        record.append(noErrors);
}
GL_EVENT(glBufferSubData, (GLenum t, GLintptr start, GLsizeiptr size, const void *p),
         (t, start, size, p), if (commands() && size) {
             if (!p && (t == GL_ARRAY_BUFFER || t == 0xffffffffu)) {
                 // No host data to copy on the negative buffer probes.
                 // Preserve glGetError for the application's own validation.
                 GLenum error = GL_INVALID_ENUM;
                 if (t == GL_ARRAY_BUFFER) {
                     GLint bound = state(GL_ARRAY_BUFFER_BINDING);
                     GLint capacity = 0;
                     GLint isMapped = 0;
                     if (bound) {
                         auto get = gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv");
                         get(t, GL_BUFFER_SIZE, &capacity);
                         get(t, GL_BUFFER_MAPPED, &isMapped);
                     }
                     if (start < 0 || size < 0 || (bound && (start > capacity || size > capacity - start)))
                         error = GL_INVALID_VALUE;
                     else if (!bound || isMapped)
                         error = GL_INVALID_OPERATION;
                     else {
                         event(0xffffffffu);
                         return;
                     }
                 }
                 Packet(13, t, uint64_t(start), uint64_t(size), uint64_t(0), uint64_t(1), error);
             } else if (!p || start < 0 || size < 0 || size_t(size) > maxBuffer)
                 event(0xffffffffu);
             else {
                 Packet record(13, t, uint64_t(start), uint64_t(size), token);
                 record.blob(p, size);
                 record.append(noErrors);
             }
         })
static bool uniformQueryProbe() {
    const char *name = std::getenv("MTK_GLES_STATE_PROBE");
    return name && (!std::strcmp(name, "get_uniformfv") || !std::strcmp(name, "get_uniformiv") ||
                    !std::strcmp(name, "get_uniformuiv") || !std::strcmp(name, "get_nuniformfv") ||
                    !std::strcmp(name, "get_nuniformiv") || !std::strcmp(name, "get_nuniformuiv"));
}
// A rejected query has no readable output. Preserve the application's
// own error check instead of reading its destination or clearing the flag.
static void rejectedUniformQuery(GLuint op, GLuint program, GLint location, GLsizei size, const void *out) {
    if (!commands() || !uniformQueryProbe()) return;
    if (!out || awaitingProbeError) {
        event(0x105u);
        return;
    }
    event(0x11eu, op, program, location, size, state(GL_CURRENT_PROGRAM));
    awaitingProbeError = true;
}
#define UNIFORM_QUERY(suffix, type, plain, robust)                                                  \
    GL_EVENT(glGetUniform##suffix, (GLuint p, GLint l, type *out), (p,l,out),                      \
             rejectedUniformQuery(plain, p, l, 0, out))                                           \
    GL_EVENT(glGetnUniform##suffix, (GLuint p, GLint l, GLsizei n, type *out), (p,l,n,out),         \
             rejectedUniformQuery(robust, p, l, n, out))
UNIFORM_QUERY(fv, GLfloat, 0x4b, 0x24a)
UNIFORM_QUERY(iv, GLint, 0x4c, 0x24b)
UNIFORM_QUERY(uiv, GLuint, 0xc5, 0x24c)
#undef UNIFORM_QUERY
static void recordUniformLocation(GLuint program, const GLchar *name, GLint result) {
    auto length = name ? std::strlen(name) : 0;
    if (!length || length > 4096 || result < 0) {
        event(0x105u);
        return;
    }
    Packet packet(0x4a, program, token);
    packet.blob(name, length);
    packet.fields(noErrors, result);
}
// The location probes use a single inactive name. A -1 result alone does
// not indicate failure: the subsequent application glGetError distinguishes it.
#define LOCATION_PROBE(fn, op)                                                                    \
    extern "C" GLint GL_APIENTRY fn(GLuint program, const GLchar *name) {                          \
        GLint result = gl<decltype(&fn)>(#fn)(program, name);                                      \
        if (op == 0x4a && (uniformProbe() || uniformQueryProbe()))                                 \
            recordUniformLocation(program, name, result);                                          \
        else if (shaderProbe() && name && !std::strcmp(name, "test") && result == -1)             \
            rejectShaderCall(op, program, uint32_t(result));                                      \
        else if (shaderProbe())                                                                   \
            event(0x105u);                                                                        \
        return result;                                                                            \
    }
LOCATION_PROBE(glGetAttribLocation, 0x39)
LOCATION_PROBE(glGetUniformLocation, 0x4a)
#undef LOCATION_PROBE
GL_EVENT(
    glBindAttribLocation, (GLuint program, GLuint index, const GLchar *attribute),
    (program, index, attribute), if (commands()) {
        auto length = attribute ? std::strlen(attribute) : 0;
        if (!length || length > 4096)
            event(0x105u);
        else if (shaderProbe() && (!gl<decltype(&glIsProgram)>("glIsProgram")(program) ||
                                   index >= GLuint(state(GL_MAX_VERTEX_ATTRIBS)) ||
                                   !std::strncmp(attribute, "gl_", 3))) {
            if (!std::strcmp(attribute, "test") || !std::strcmp(attribute, "gl_test"))
                rejectShaderCall(2, program, index, attribute[0] == 'g');
            else
                event(0x105u);
        }
        else {
            Packet packet(2, program, index, token);
            packet.blob(attribute, length);
            packet.append(noErrors);
        }
    })
// Keep error probes separate from successful VAO resets. Capture only
// the presence of the unused array for a negative object count.
static void vertexArrayProbe(uint32_t op, GLuint arg, GLuint extra = 0, GLint limit = 0) {
    event(0x11au, op, arg, extra, limit);
    awaitingProbeError = true;
}
static void vertexArrayIndex(uint32_t op, GLuint index, GLuint divisor = 0) {
    GLint limit = vertexProbe(VertexProbe::Attributes) ? state(GL_MAX_VERTEX_ATTRIBS) : 0;
    if (limit > 0 && index >= GLuint(limit))
        vertexArrayProbe(op, index, divisor, limit);
    else if (op == 0xef)
        recordGL(op, index, divisor);
    else
        recordGL(op, index);
}
template <class T>
static void currentVertexAttrib(uint32_t op, GLuint i, GLenum pname, const T *out) {
    if (!commands() || !std::getenv("MTK_GLES_ATTRIB_QUERY") || pname != GL_CURRENT_VERTEX_ATTRIB)
        return;
    GLint limit = state(GL_MAX_VERTEX_ATTRIBS);
    if (!out || limit <= 0 || i >= GLuint(limit)) {
        event(0x105u);
        return;
    }
    Packet packet(op, i, pname, token, noErrors);
    packet.blob(out, 4, sizeof(T));
}
GL_EVENT(glGetVertexAttribfv, (GLuint i, GLenum pname, GLfloat *out), (i, pname, out),
         currentVertexAttrib(0x4e, i, pname, out))
GL_EVENT(glGetVertexAttribiv, (GLuint i, GLenum pname, GLint *out), (i, pname, out),
         currentVertexAttrib(0x4f, i, pname, out))
GL_EVENT(glEnableVertexAttribArray, (GLuint i), (i), vertexArrayIndex(43, i))
GL_EVENT(glDisableVertexAttribArray, (GLuint i), (i), vertexArrayIndex(39, i))
GL_EVENT(glVertexAttribPointer,
         (GLuint i, GLint size, GLenum type, GLboolean norm, GLsizei stride, const void *p),
         (i, size, type, norm, stride, p), attribPointer(i, size, type, norm, stride, p))
GL_EVENT(glVertexAttribIPointer,
         (GLuint i, GLint size, GLenum type, GLsizei stride, const void *p),
         (i, size, type, stride, p), attribPointer(i, size, type, GL_FALSE, stride, p, true))
// Keep separate GLES 3.1 binding and format calls in order. A binding can
// serve multiple attributes, and a zero binding stride repeats one element.
GL_EVENT(glBindVertexBuffer, (GLuint binding, GLuint buffer, GLintptr offset, GLsizei stride),
         (binding, buffer, offset, stride), recordGL(0xf9, binding, buffer, int64_t(offset), stride))
GL_EVENT(glVertexAttribBinding, (GLuint i, GLuint binding), (i, binding), recordGL(0x136, i, binding))
GL_EVENT(glVertexAttribFormat,
         (GLuint i, GLint size, GLenum type, GLboolean norm, GLuint relative),
         (i, size, type, norm, relative),
         if (vertexProbe(VertexProbe::Attributes)) recordAttribFormat(0x137, i, size, type, norm, relative);
         else recordGL(0x137, i, size, type, uint32_t(norm), relative))
GL_EVENT(glVertexAttribIFormat, (GLuint i, GLint size, GLenum type, GLuint relative),
         (i, size, type, relative),
         if (vertexProbe(VertexProbe::Attributes)) recordAttribFormat(0x138, i, size, type, GL_FALSE, relative);
         else recordGL(0x138, i, size, type, relative))
GL_EVENT(glVertexBindingDivisor, (GLuint binding, GLuint divisor),
         (binding, divisor), recordGL(0x139, binding, divisor))
// Preserve the exact setter variant on rejected indices. The application
// observes the error itself, after the final component has been recorded.
static bool beginAttribValueProbe(uint32_t op, GLuint index) {
    if (!vertexProbe(VertexProbe::Attributes)) return false;
    GLint limit = state(GL_MAX_VERTEX_ATTRIBS);
    if (limit <= 0 || index < GLuint(limit)) return false;
    event(0x117u, op, index, limit);
    awaitingProbeError = true;
    return true;
}
static bool integerAttributeIndex(GLuint index) {
    if (!commands())
        return false;
    if (index >= 32 || GLint(index) >= state(GL_MAX_VERTEX_ATTRIBS)) {
        event(0x105u);
        return false;
    }
    return true;
}
template <class... T> static void attribValue(uint32_t code, GLuint index, T... values) {
    if (beginAttribValueProbe(code, index))
        (put(values), ...);
    else if (code < 0xf0 || integerAttributeIndex(index))
        recordGL(code, index, values...);
}
template <class T> static void integerAttributeVector(uint32_t code, GLuint index, const T *v) {
    if (!v) {
        event(0x105u);
        return;
    }
    if (beginAttribValueProbe(code + 1, index)) {
        for (unsigned j = 0; j < 4; ++j) put(v[j]);
        return;
    }
    if (!integerAttributeIndex(index)) return;
    // PVRCarbon 0.17 misplays its own counted I4iv/I4uiv arrays. The
    // corresponding scalar setter preserves all four 32-bit components.
    recordGL(code, index, v[0], v[1], v[2], v[3]);
}
GL_EVENT(glVertexAttribI4i, (GLuint i, GLint x, GLint y, GLint z, GLint w), (i, x, y, z, w),
         attribValue(0xf0, i, x, y, z, w))
GL_EVENT(glVertexAttribI4ui, (GLuint i, GLuint x, GLuint y, GLuint z, GLuint w), (i, x, y, z, w),
         attribValue(0xf2, i, x, y, z, w))
GL_EVENT(glVertexAttribI4iv, (GLuint i, const GLint *v), (i, v), integerAttributeVector(0xf0, i, v))
GL_EVENT(glVertexAttribI4uiv, (GLuint i, const GLuint *v), (i, v), integerAttributeVector(0xf2, i, v))
GL_EVENT(glVertexAttrib1f, (GLuint i, GLfloat a), (i, a), attribValue(0x84, i, a))
GL_EVENT(glVertexAttrib2f, (GLuint i, GLfloat a, GLfloat b), (i, a, b), attribValue(0x86, i, a, b))
GL_EVENT(glVertexAttrib3f, (GLuint i, GLfloat a, GLfloat b, GLfloat c), (i, a, b, c),
         attribValue(0x88, i, a, b, c))
GL_EVENT(glVertexAttrib4f, (GLuint i, GLfloat a, GLfloat b, GLfloat c, GLfloat d), (i, a, b, c, d),
         attribValue(0x8a, i, a, b, c, d))
// Unlike a variable-size uniform, each attribute vector has a fixed
// number of inline float words immediately following its pointer token.
static void recordAttribute(GLuint index, unsigned count, const GLfloat *values) {
    if (!commands()) return;
    if (!values) {
        event(0x105u);
        return;
    }
    if (beginAttribValueProbe(0x83u + 2 * count, index)) {
        for (unsigned j = 0; j < count; ++j) put(values[j]);
        return;
    }
    Packet packet(0x83u + 2 * count, index, token);
    for (unsigned j = 0; j < count; ++j)
        packet.append(values[j]);
    packet.append(noErrors);
}
GL_EVENT(glVertexAttrib1fv, (GLuint i, const GLfloat *v), (i, v), recordAttribute(i, 1, v))
GL_EVENT(glVertexAttrib2fv, (GLuint i, const GLfloat *v), (i, v), recordAttribute(i, 2, v))
GL_EVENT(glVertexAttrib3fv, (GLuint i, const GLfloat *v), (i, v), recordAttribute(i, 3, v))
GL_EVENT(glVertexAttrib4fv, (GLuint i, const GLfloat *v), (i, v), recordAttribute(i, 4, v))
GL_EVENT(glVertexAttribDivisor, (GLuint i, GLuint divisor), (i, divisor),
         vertexArrayIndex(0xef, i, divisor))
// PVRCarbon 2026 R2 cannot replay even its own glUniform1f call when
// only a pipeline supplies the active program. Encode that exact target.
static void recordUniform1f(GLint location, GLfloat x) {
    if (commands() && usedActiveShaderProgram && !state(GL_CURRENT_PROGRAM)) {
        GLuint pipeline = state(GL_PROGRAM_PIPELINE_BINDING);
        if (pipeline) {
            GLint active = 0;
            gl<decltype(&glGetProgramPipelineiv)>("glGetProgramPipelineiv")(
                pipeline, GL_ACTIVE_PROGRAM, &active);
            if (active) {
                recordGL(0x111, GLuint(active), location, x);
                return;
            }
        }
    }
    recordUniform(0x6f, location, x);
}
GL_EVENT(glUniform1f, (GLint i, GLfloat x), (i, x), recordUniform1f(i, x))
GL_EVENT(glUniform1i, (GLint i, GLint x), (i, x), recordUniform(0x71, i, x))
GL_EVENT(glUniform4f, (GLint i, GLfloat a, GLfloat b, GLfloat c, GLfloat d), (i, a, b, c, d),
         recordUniform(0x7b, i, a, b, c, d))
GL_EVENT(glClearDepthf, (GLfloat value), (value), recordGL(17, value))
GL_EVENT(glClearStencil, (GLint value), (value), recordGL(18, value))
// Only rejected setters in the negative coverage tests are immediately
// followed by glGetError. Preserve masks and signed reference values as data.
template <class... Args>
static void recordRaster(uint32_t op, bool invalid, Args... args) {
    if (invalid && fragmentProbe()) {
        event(0x114u, op, args...);
        awaitingProbeError = true;
    } else if (op == 96 || op == 141) {
        event(op, args...);
    } else {
        recordGL(op, args...);
    }
}
GL_EVENT(glDepthFunc, (GLenum x), (x), recordRaster(34, x == UINT32_MAX, x))
GL_EVENT(glDepthMask, (GLboolean x), (x), recordGL(35, uint32_t(x)))
GL_EVENT(glDepthRangef, (GLfloat a, GLfloat b), (a, b), recordGL(36, a, b))
GL_EVENT(glSampleCoverage, (GLfloat value, GLboolean invert), (value, invert),
         recordGL(0x5f, value, uint32_t(invert)))
GL_EVENT(glMinSampleShading, (GLfloat value), (value), recordGL(0x313, value))
GL_EVENT(glMinSampleShadingOES, (GLfloat value), (value), recordGL(0x313, value))
GL_EVENT(glStencilMask, (GLuint mask), (mask), recordGL(101, mask))
GL_EVENT(glStencilFunc, (GLenum func, GLint ref, GLuint mask), (func, ref, mask),
         recordRaster(99, func == UINT32_MAX, func, ref, mask))
GL_EVENT(glStencilOp, (GLenum a, GLenum b, GLenum c), (a, b, c),
         recordRaster(103, a == UINT32_MAX || b == UINT32_MAX || c == UINT32_MAX, a, b, c))
#define VERTEX_ARRAY(suffix)                                                                       \
    GL_EVENT(glGenVertexArrays##suffix, (GLsizei n, GLuint * ids), (n, ids),                       \
             if (vertexProbe(VertexProbe::Attributes) && n == -1)                        \
                 vertexArrayProbe(0x329, uint32_t(n), ids != nullptr);                             \
             else names(0x329, n, ids, true))                                                      \
    GL_EVENT(glBindVertexArray##suffix, (GLuint id), (id),                                         \
             if (vertexProbe(VertexProbe::Attributes) && id == UINT32_MAX)               \
                 vertexArrayProbe(0x327, id);                                                      \
             else recordGL(0x327, id))                                                             \
    GL_EVENT(glDeleteVertexArrays##suffix, (GLsizei n, const GLuint *ids), (n, ids),               \
             if (vertexProbe(VertexProbe::Attributes) && n == -1)                        \
                 vertexArrayProbe(0x328, uint32_t(n), ids != nullptr);                             \
             else names(0x328, n, ids, false))
VERTEX_ARRAY()
VERTEX_ARRAY(OES)
#undef VERTEX_ARRAY

// A rejected allocation must not replace the FBO's current image dimensions.
extern "C" void GL_APIENTRY glTexImage2D(GLenum target, GLint level, GLint internal, GLsizei w,
                                         GLsizei h, GLint border, GLenum fmt, GLenum type,
                                         const void *data) {
    gl<decltype(&glTexImage2D)>("glTexImage2D")(target, level, internal, w, h, border, fmt, type,
                                                data);
    const bool unpack = commands() && state(GL_PIXEL_UNPACK_BUFFER_BINDING) != 0;
    const GLenum error = image2DError(target, level, internal, 0, 0, w, h, border, fmt,
                                      type, false, unpack, data);
    if (!error && target == GL_TEXTURE_2D) {
        GLuint id = state(GL_TEXTURE_BINDING_2D);
        if (id) (*texture2D(id))[level] = {w, h};
    }
    if (!commands() || (!error && !w && !h && !data))
        return;
    if (recordUnpack2D(0x69, error, unpack, data, target, level, internal, w, h, border, fmt, type))
        return;
    // A zero-sized level affects texture completeness. Its client pointer
    // can be non-null, but the transfer consumes no bytes, even with padding.
    const bool cube = target >= GL_TEXTURE_CUBE_MAP_POSITIVE_X &&
                      target <= GL_TEXTURE_CUBE_MAP_NEGATIVE_Z;
    if ((target == GL_TEXTURE_2D || cube) && (!w || !h) && w <= 8192 && h <= 8192 &&
        texelBytes(fmt, type)) {
        if (data)
            recordGL(0x69, target, level, internal, w, h, border, fmt, type, token, uint64_t(0));
        else
            recordGL(0x69, target, level, internal, w, h, border, fmt, type, uint64_t(0));
        return;
    }
    if (w <= 0 || h <= 0 || w > 8192 || h > 8192 || border ||
        (data && (!pixelBytes(w, h, fmt, type) || state(GL_UNPACK_ROW_LENGTH) ||
                  state(GL_UNPACK_SKIP_ROWS) || state(GL_UNPACK_SKIP_PIXELS)))) {
        event(0xffffffffu);
        return;
    }
    Packet packet(0x69, target, level, internal, w, h, border, fmt, type,
                  data ? token : uint64_t(0));
    if (data) {
        packet.blob(data, pixelBytes(w, h, fmt, type));
        if (target == GL_TEXTURE_2D && fmt == GL_RGBA && type == GL_UNSIGNED_BYTE) {
            GLuint id = state(GL_TEXTURE_BINDING_2D);
            if (id) (*texture2D(id))[level].uploaded = true;
        }
    }
    packet.append(noErrors);
}
GL_EVENT(glGenRenderbuffers, (GLsizei n, GLuint *ids), (n, ids), names(0x33, n, ids, true))
GL_EVENT(glDeleteRenderbuffers, (GLsizei n, const GLuint *ids), (n, ids),
         names(0x1f, n, ids, false))
GL_EVENT(glBindRenderbuffer, (GLenum t, GLuint id), (t, id),
         if (!id && (t == GL_INVALID_INDEX || t == GL_FRAMEBUFFER))
             Packet(5, t, id, uint64_t(1), uint32_t(GL_INVALID_ENUM));
         else if (id || graphics) recordGL(5, t, id))
void recordRenderbufferStorage(GLenum target, GLenum fmt, GLsizei w, GLsizei h) {
    if (!commands()) return;
    GLenum error = GL_NO_ERROR;
    if (target != GL_RENDERBUFFER || fmt == GL_INVALID_INDEX)
        error = GL_INVALID_ENUM;
    else if (w < 0 || h < 0 || std::max(w, h) > state(GL_MAX_RENDERBUFFER_SIZE))
        error = GL_INVALID_VALUE;
    if (error)
        Packet(0x5e, target, fmt, w, h, uint64_t(1), error);
    else
        recordGL(0x5e, target, fmt, w, h);
}
GL_EVENT(glRenderbufferStorage, (GLenum t, GLenum fmt, GLsizei w, GLsizei h), (t, fmt, w, h),
         recordRenderbufferStorage(t, fmt, w, h))
static void renderbufferQuery(GLenum target, GLenum pname, const GLint *value) {
    if (!commands() || !std::getenv("MTK_GLES_RBO_QUERY")) return;
    // Require a bound object before inspecting the scalar output. A rejected
    // query need not initialize its destination.
    if (target != GL_RENDERBUFFER || !value || !state(GL_RENDERBUFFER_BINDING) ||
        (pname != GL_RENDERBUFFER_SAMPLES && pname != GL_RENDERBUFFER_WIDTH &&
         pname != GL_RENDERBUFFER_HEIGHT && pname != GL_RENDERBUFFER_INTERNAL_FORMAT &&
         (pname < GL_RENDERBUFFER_RED_SIZE || pname > GL_RENDERBUFFER_STENCIL_SIZE))) {
        event(0xffffffffu);
        return;
    }
    Packet packet(0x42, target, pname, token, noErrors);
    packet.blob(value, 1, sizeof(GLint));
}
GL_EVENT(glGetRenderbufferParameteriv, (GLenum t, GLenum pname, GLint *value), (t, pname, value),
         renderbufferQuery(t, pname, value))

// Infer rejected attachments without consuming the application's GL error.
// A rejected call must not replace the tracked readback attachment.
GLenum attachmentError(GLenum target, GLenum slot) {
    if ((target != GL_FRAMEBUFFER && target != GL_READ_FRAMEBUFFER && target != GL_DRAW_FRAMEBUFFER) ||
        slot == GL_INVALID_INDEX || slot == GL_BACK)
        return GL_INVALID_ENUM;
    return state(target == GL_READ_FRAMEBUFFER ? GL_READ_FRAMEBUFFER_BINDING : GL_FRAMEBUFFER_BINDING)
            ? GL_NO_ERROR : GL_INVALID_OPERATION;
}
void recordRenderbufferAttachment(GLenum target, GLenum slot, GLenum kind, GLuint id) {
    if (!commands()) {
        attach2D(target, slot, 0);
        return;
    }
    GLenum error = attachmentError(target, slot);
    if (!error && id && kind != GL_RENDERBUFFER)
        error = GL_INVALID_ENUM;
    if (!error && id && !gl<decltype(&glIsRenderbuffer)>("glIsRenderbuffer")(id))
        error = GL_INVALID_OPERATION;
    if (error)
        Packet(0x2e, target, slot, kind, id, uint64_t(1), error);
    else {
        attach2D(target, slot, 0);
        recordGL(0x2e, target, slot, kind, id);
    }
}
GL_EVENT(glFramebufferRenderbuffer, (GLenum t, GLenum attach, GLenum target, GLuint id),
         (t, attach, target, id), recordRenderbufferAttachment(t, attach, target, id))

GL_EVENT(glClearColor, (GLfloat r, GLfloat g, GLfloat b, GLfloat a), (r, g, b, a),
         event(16, r, g, b, a))
GL_EVENT(glClear, (GLbitfield bits), (bits),
         event(15, bits);
         dirty = true;
         // A floating-point renderbuffer can be cleared and read without a draw.
         if ((bits & GL_COLOR_BUFFER_BIT) &&
             !(bits & ~(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT | GL_STENCIL_BUFFER_BIT)))
             colorAttachmentCleared = true)
GL_EVENT(glClearBufferfi, (GLenum buffer, GLint slot, GLfloat depth, GLint stencil),
         (buffer, slot, depth, stencil), clearDepthStencil(buffer, slot, depth, stencil))
GL_EVENT(glClearBufferfv, (GLenum buffer, GLint slot, const GLfloat *value),
         (buffer, slot, value), clearValues(0x97, buffer, slot, value))
GL_EVENT(glClearBufferiv, (GLenum buffer, GLint slot, const GLint *value),
         (buffer, slot, value), clearValues(0x98, buffer, slot, value))
GL_EVENT(glClearBufferuiv, (GLenum buffer, GLint slot, const GLuint *value),
         (buffer, slot, value), clearValues(0x99, buffer, slot, value))
GL_EVENT(glColorMask, (GLboolean r, GLboolean g, GLboolean b, GLboolean a), (r, g, b, a),
         event(19, r, g, b, a))
#include "gles_state.inc"
static void recordCapability(uint32_t op, GLenum x) {
    if (x == UINT32_MAX && std::getenv("MTK_GLES_STATE_PROBE"))
        rejectedState(op, x);
    else if (cap(x))
        event(op, x);
}
GL_EVENT(glEnable, (GLenum x), (x), recordCapability(42, x))
GL_EVENT(glDisable, (GLenum x), (x), recordCapability(38, x))
GL_EVENT(glScissor, (GLint x, GLint y, GLsizei w, GLsizei h), (x, y, w, h),
         recordRaster(96, w < 0 || h < 0, x, y, w, h))
GL_EVENT(glViewport, (GLint x, GLint y, GLsizei w, GLsizei h), (x, y, w, h),
         recordRaster(141, w < 0 || h < 0, x, y, w, h))
GL_EVENT(glAttachShader, (GLuint program, GLuint shader), (program, shader),
         if (shaderProbe()) rejectShaderCall(1, program, shader);
         else recordGL(1, program, shader))
GL_EVENT(glDetachShader, (GLuint program, GLuint shader), (program, shader),
         if (shaderProbe()) rejectShaderCall(37, program, shader);
         else recordGL(37, program, shader))
GL_EVENT(glProgramParameteri, (GLuint program, GLenum pname, GLint value), (program, pname, value),
         if (shaderProbe() && (!gl<decltype(&glIsProgram)>("glIsProgram")(program) ||
                               pname == 0xffffffffu || (value != 0 && value != 1)))
             rejectShaderCall(0xd2, program, pname, value);
         else recordGL(0xd2, program, pname, value))
GL_EVENT(glUseProgram, (GLuint id), (id),
         if (shaderProbe() && id && (!gl<decltype(&glIsProgram)>("glIsProgram")(id) ||
                                     (state(GL_TRANSFORM_FEEDBACK_ACTIVE) &&
                                      !state(GL_TRANSFORM_FEEDBACK_PAUSED))))
             rejectShaderCall(130, id);
         else if (id || compute || graphics || uniformProbe()) recordGL(130, id))
GL_EVENT(glGenProgramPipelines, (GLsizei n, GLuint *ids), (n, ids), names(0x101, n, ids, true))
GL_EVENT(glDeleteProgramPipelines, (GLsizei n, const GLuint *ids), (n, ids),
         names(0xfb, n, ids, false))
GL_EVENT(glBindProgramPipeline, (GLuint pipeline), (pipeline), recordGL(0xf8, pipeline))
GL_EVENT(glUseProgramStages, (GLuint pipeline, GLbitfield stages, GLuint program),
         (pipeline, stages, program), recordGL(0x134, pipeline, stages, program))
GL_EVENT(glActiveShaderProgram, (GLuint pipeline, GLuint program), (pipeline, program),
         usedActiveShaderProgram = true; recordGL(0xf6, pipeline, program))
GL_EVENT(glValidateProgramPipeline, (GLuint pipeline), (pipeline), recordGL(0x135, pipeline))
extern "C" void GL_APIENTRY glDeleteShader(GLuint id) {
    const bool rejected = shaderProbe() && id && !gl<decltype(&glIsShader)>("glIsShader")(id);
    gl<decltype(&glDeleteShader)>("glDeleteShader")(id);
    if (rejected)
        rejectShaderCall(32, id);
    else
        recordGL(32, id);
}
GL_EVENT(glShaderBinary, (GLsizei count, const GLuint *ids, GLenum format, const void *data, GLsizei length),
         (count, ids, format, data, length),
         if (shaderProbe() && count == 1 && ids && format == 0xffffffffu && !data && !length)
             rejectShaderCall(97, ids[0], format);
         else event(0xffffffffu))
// Only the negative shader probes use these hooks. Keep a verified export
// for both rejected imports. Never read undefined outputs after an error.
static std::vector<unsigned char> shaderExport;
extern "C" void GL_APIENTRY glGetProgramBinary(GLuint program, GLsizei capacity, GLsizei *length,
                                                GLenum *format, void *data) {
    gl<decltype(&glGetProgramBinary)>("glGetProgramBinary")(program, capacity, length, format, data);
    if (!shaderProbe()) return;
    shaderExport.clear();
    if (!length || !format || !data || capacity < 0 || capacity > (16 << 20) ||
        !gl<decltype(&glIsProgram)>("glIsProgram")(program)) {
        event(0xffffffffu);
        return;
    }
    GLint size = -1, linked = -1;
    auto query = gl<decltype(&glGetProgramiv)>("glGetProgramiv");
    query(program, GL_LINK_STATUS, &linked);
    query(program, GL_PROGRAM_BINARY_LENGTH, &size);
    if (!capacity || (linked == GL_TRUE && capacity == size - 1)) {
        rejectShaderCall(0xbb, program, capacity);
        return;
    }
    if (linked != GL_TRUE || capacity != size || *length != capacity || *format != 0x875f) {
        event(0xffffffffu);
        return;
    }
    auto first = static_cast<const unsigned char *>(data);
    shaderExport.assign(first, first + capacity);
    Packet packet(0xbb, program, capacity, token, token, token, noErrors, *length, *format);
    packet.blob(data, capacity);
}
extern "C" void GL_APIENTRY glProgramBinary(GLuint id, GLenum format, const void *data, GLsizei length) {
    gl<decltype(&glProgramBinary)>("glProgramBinary")(id, format, data, length);
    if (!shaderProbe()) return;
    if (length > 0 && data && shaderExport.size() == size_t(length) &&
        ((format == 0x875f && gl<decltype(&glIsShader)>("glIsShader")(id)) ||
         (format == 0xffffffffu && gl<decltype(&glIsProgram)>("glIsProgram")(id))) &&
        !std::memcmp(shaderExport.data(), data, length))
        rejectShaderCall(0xd1, id, format, length);
    else
        event(0xffffffffu);
}
extern "C" void GL_APIENTRY glDeleteProgram(GLuint id) {
    const bool rejected = shaderProbe() && id && !gl<decltype(&glIsProgram)>("glIsProgram")(id);
    gl<decltype(&glDeleteProgram)>("glDeleteProgram")(id);
    if (rejected)
        rejectShaderCall(30, id);
    else
        recordGL(30, id);
}
GL_EVENT(glValidateProgram, (GLuint id), (id),
         if (shaderProbe() && !gl<decltype(&glIsProgram)>("glIsProgram")(id))
             rejectShaderCall(131, id);
         else recordGL(131, id))
template <typename T>
static void recordBufferQuery(uint32_t opcode, GLenum target, GLenum pname, const T *value) {
    if (!commands() || !stateMap(target))
        return;
    if (!value || (pname != GL_BUFFER_ACCESS_FLAGS && pname != GL_BUFFER_MAPPED &&
                   pname != GL_BUFFER_MAP_OFFSET && pname != GL_BUFFER_MAP_LENGTH &&
                   pname != GL_BUFFER_SIZE && pname != GL_BUFFER_USAGE)) {
        event(0xffffffffu);
        return;
    }
    Packet packet(opcode, target, pname, token, noErrors);
    packet.blob(value, 1, sizeof(T));
}
GL_EVENT(glGetBufferParameteriv, (GLenum target, GLenum pname, GLint *value),
         (target, pname, value), recordBufferQuery(0x3b, target, pname, value))
GL_EVENT(glGetBufferParameteri64v, (GLenum target, GLenum pname, GLint64 *value),
         (target, pname, value), recordBufferQuery(0xb4, target, pname, value))
// Preserve failures without consuming the application's GL error. A successful
// flush records a separate Carbon buffer write immediately before the GL call.
void recordFlush(GLenum target, GLintptr offset, GLsizeiptr size) {
    if (!commands()) return;
    GLenum error = GL_NO_ERROR;
    const GLenum binding = bufferBinding(target);
    const GLuint bound = binding ? GLuint(state(binding)) : 0;
    GLint flags = 0;
    GLint64 length = 0;
    if (target == 0xffffffffu) {
        error = GL_INVALID_ENUM;
    } else if (target == GL_ARRAY_BUFFER || (mapped.flushBuffer && target == mapped.target)) {
        if (bound) {
            gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv")(
                target, GL_BUFFER_ACCESS_FLAGS, &flags);
            gl<decltype(&glGetBufferParameteri64v)>("glGetBufferParameteri64v")(
                target, GL_BUFFER_MAP_LENGTH, &length);
        }
        if (!(flags & GL_MAP_FLUSH_EXPLICIT_BIT))
            error = GL_INVALID_OPERATION;
        else if (offset < 0 || size < 0 || offset > length || size > length - offset)
            error = GL_INVALID_VALUE;
    }
    if (error) {
        Packet(0xab, target, int64_t(offset), int64_t(size), uint64_t(1), error);
        return;
    }
    if (!size) return;
    if (!bound || bound != mapped.flushBuffer || target != mapped.target ||
        GLbitfield(flags) != mapped.access || length != GLint64(mapped.length)) {
        event(0xffffffffu);
        return;
    }
    void *ptr = nullptr;
    gl<decltype(&glGetBufferPointerv)>("glGetBufferPointerv")(target, GL_BUFFER_MAP_POINTER, &ptr);
    if (!ptr || ptr != mapped.address) {
        event(0xffffffffu);
        return;
    }
    // Offsets in both packets are relative to the start of the mapped range.
    Packet(0x20001, bound, int64_t(offset)).blob(static_cast<const uint8_t *>(ptr) + offset, size);
    recordGL(0xab, target, int64_t(offset), int64_t(size));
}
GL_EVENT(glFlushMappedBufferRange, (GLenum target, GLintptr offset, GLsizeiptr size),
         (target, offset, size), recordFlush(target, offset, size))
GL_EVENT(glGenBuffers, (GLsizei n, GLuint *ids), (n, ids), names(49, n, ids, true))
GL_EVENT(glDeleteBuffers, (GLsizei n, const GLuint *ids), (n, ids), names(28, n, ids, false))
GL_EVENT(glBindBuffer, (GLenum target, GLuint id), (target, id),
         if (id || graphics || target == GL_ARRAY_BUFFER || target == GL_ELEMENT_ARRAY_BUFFER ||
             target == GL_COPY_READ_BUFFER || target == GL_COPY_WRITE_BUFFER || target == GL_TEXTURE_BUFFER ||
             target == GL_PIXEL_UNPACK_BUFFER || (pboBound && target == GL_PIXEL_PACK_BUFFER))
             recordGL(3, target, id);
         if (target == GL_PIXEL_PACK_BUFFER) pboBound = id != 0)
GL_EVENT(glBindBufferBase, (GLenum target, GLuint slot, GLuint id), (target, slot, id),
         if (id || graphics) recordGL(0x90, target, slot, id))
GL_EVENT(glBindBufferRange,
         (GLenum target, GLuint slot, GLuint id, GLintptr offset, GLsizeiptr length),
         (target, slot, id, offset, length),
         if (id || graphics) recordGL(0x91, target, slot, id, uint64_t(offset), uint64_t(length)))
#define VECTOR(name, type, code, components)                                                       \
    GL_EVENT(name, (GLint location, GLsizei count, const type *data), (location, count, data),     \
             uniformArray(code, location, count, data, components))
#define MATRIX(name, code, components)                                                             \
    GL_EVENT(name, (GLint location, GLsizei count, GLboolean transpose, const GLfloat *data),      \
             (location, count, transpose, data),                                                   \
             uniformArray(code, location, count, data, components, transpose))
VECTOR(glUniform1fv, GLfloat, 0x70, 1)
VECTOR(glUniform2fv, GLfloat, 0x74, 2)
VECTOR(glUniform3fv, GLfloat, 0x78, 3)
VECTOR(glUniform4fv, GLfloat, 0x7c, 4)
VECTOR(glUniform1iv, GLint, 0x72, 1)
VECTOR(glUniform2iv, GLint, 0x76, 2)
VECTOR(glUniform3iv, GLint, 0x7a, 3)
VECTOR(glUniform4iv, GLint, 0x7e, 4)
VECTOR(glUniform1uiv, GLuint, 0xe0, 1)
VECTOR(glUniform2uiv, GLuint, 0xe2, 2)
VECTOR(glUniform3uiv, GLuint, 0xe4, 3)
VECTOR(glUniform4uiv, GLuint, 0xe6, 4)
MATRIX(glUniformMatrix2fv, 0x7f, 4)
MATRIX(glUniformMatrix3fv, 0x80, 9)
MATRIX(glUniformMatrix4fv, 0x81, 16)
MATRIX(glUniformMatrix2x3fv, 0xe8, 6)
MATRIX(glUniformMatrix2x4fv, 0xe9, 8)
MATRIX(glUniformMatrix3x2fv, 0xea, 6)
MATRIX(glUniformMatrix3x4fv, 0xeb, 12)
MATRIX(glUniformMatrix4x2fv, 0xec, 8)
MATRIX(glUniformMatrix4x3fv, 0xed, 12)
#undef VECTOR
#undef MATRIX

// PVR pairs each glProgramUniform value call with its array variant. Advancing
// one vector width skips the float, signed and unsigned pairs (six opcodes).
#define PROGRAM_VECTOR(name, type, code, width)                                                    \
    GL_EVENT(name, (GLuint program, GLint loc, GLsizei count, const type *data),                   \
             (program, loc, count, data),                                                          \
             uniformArray(code, loc, count, data, width, -1, &program))
#define PROGRAM_UNIFORMS(suffix, type, base)                                                       \
    GL_EVENT(glProgramUniform1##suffix, (GLuint p, GLint loc, type x),                             \
             (p, loc, x), recordGL(base, p, loc, x))                                               \
    GL_EVENT(glProgramUniform2##suffix, (GLuint p, GLint loc, type x, type y),                     \
             (p, loc, x, y), recordGL(base + 6, p, loc, x, y))                                     \
    GL_EVENT(glProgramUniform3##suffix, (GLuint p, GLint loc, type x, type y, type z),             \
             (p, loc, x, y, z), recordGL(base + 12, p, loc, x, y, z))                              \
    GL_EVENT(glProgramUniform4##suffix, (GLuint p, GLint loc, type x, type y, type z, type w),     \
             (p, loc, x, y, z, w), recordGL(base + 18, p, loc, x, y, z, w))                        \
    PROGRAM_VECTOR(glProgramUniform1##suffix##v, type, base + 1, 1)                                \
    PROGRAM_VECTOR(glProgramUniform2##suffix##v, type, base + 7, 2)                                \
    PROGRAM_VECTOR(glProgramUniform3##suffix##v, type, base + 13, 3)                               \
    PROGRAM_VECTOR(glProgramUniform4##suffix##v, type, base + 19, 4)
PROGRAM_UNIFORMS(f, GLfloat, 0x111)
PROGRAM_UNIFORMS(i, GLint, 0x113)
PROGRAM_UNIFORMS(ui, GLuint, 0x115)
#undef PROGRAM_UNIFORMS
#undef PROGRAM_VECTOR
#define PROGRAM_MATRIX(name, code, components)                                                     \
    GL_EVENT(name,                                                                                 \
             (GLuint program, GLint loc, GLsizei count, GLboolean transpose, const GLfloat *data), \
             (program, loc, count, transpose, data),                                               \
             uniformArray(code, loc, count, data, components, transpose, &program))
PROGRAM_MATRIX(glProgramUniformMatrix2fv, 0x129, 4)
PROGRAM_MATRIX(glProgramUniformMatrix2x3fv, 0x12a, 6)
PROGRAM_MATRIX(glProgramUniformMatrix2x4fv, 0x12b, 8)
PROGRAM_MATRIX(glProgramUniformMatrix3fv, 0x12c, 9)
PROGRAM_MATRIX(glProgramUniformMatrix3x2fv, 0x12d, 6)
PROGRAM_MATRIX(glProgramUniformMatrix3x4fv, 0x12e, 12)
PROGRAM_MATRIX(glProgramUniformMatrix4fv, 0x12f, 16)
PROGRAM_MATRIX(glProgramUniformMatrix4x2fv, 0x130, 8)
PROGRAM_MATRIX(glProgramUniformMatrix4x3fv, 0x131, 12)
#undef PROGRAM_MATRIX

GL_EVENT(glUniform1ui, (GLint location, GLuint value), (location, value),
         recordUniform(0xdf, location, value))
GL_EVENT(glUniform2ui, (GLint i, GLuint x, GLuint y), (i, x, y), recordUniform(0xe1, i, x, y))
GL_EVENT(glUniform3ui, (GLint i, GLuint x, GLuint y, GLuint z), (i, x, y, z),
         recordUniform(0xe3, i, x, y, z))
GL_EVENT(glUniform4ui, (GLint i, GLuint x, GLuint y, GLuint z, GLuint w), (i, x, y, z, w),
         recordUniform(0xe5, i, x, y, z, w))
GL_EVENT(glUniformBlockBinding, (GLuint program, GLuint index, GLuint slot), (program, index, slot),
         if (shaderProbe()) {
             GLint count = 0;
             if (gl<decltype(&glIsProgram)>("glIsProgram")(program))
                 gl<decltype(&glGetProgramiv)>("glGetProgramiv")(program, GL_ACTIVE_UNIFORM_BLOCKS, &count);
             if (index >= GLuint(count)) {
                 rejectShaderCall(0xe7, program, index, slot);
                 return;
             }
         }
         recordGL(0xe7, program, index, slot))
GL_EVENT(glMemoryBarrier, (GLbitfield flags), (flags), recordGL(0x10f, flags))
GL_EVENT(glGenTextures, (GLsizei n, GLuint *ids), (n, ids), names(0x34, n, ids, true))
GL_EVENT(glDeleteTextures, (GLsizei n, const GLuint *ids), (n, ids),
         for (GLsizei i = 0; ids && i < n; ++i) {
             textures2D.erase(ids[i]);
             textureTargets.erase(ids[i]);
         }
         names(0x21, n, ids, false))
GL_EVENT(
    glBindTexture, (GLenum t, GLuint id), (t, id),
    if (commands() && id) {
        if (t == GL_NONE || t == GL_FRAMEBUFFER) {
            Packet(6, t, id, uint64_t(1), uint32_t(GL_INVALID_ENUM));
            return;
        }
        if (textureTargets.emplace(id, t).first->second != t) {
            Packet(6, t, id, uint64_t(1), uint32_t(GL_INVALID_OPERATION));
            return;
        }
    }
    if (commands() && (id || graphics)) {
        GLint unit = state(GL_ACTIVE_TEXTURE);
        if (unit != activeTexture) {
            recordGL(0, unit);
            activeTexture = unit;
        }
    } if (id || textureBound || graphics) recordGL(6, t, id);
    textureBound = id != 0)
// A buffer texture references a buffer object by name, independent of
// glBindBuffer(GL_TEXTURE_BUFFER). Keep that relationship across uploads.
#define TEX_BUFFER_EVENTS(suffix)                                                                  \
    GL_EVENT(glTexBuffer##suffix, (GLenum t, GLenum fmt, GLuint id), (t, fmt, id),                 \
             recordGL(0x21b, t, fmt, id))                                                          \
    GL_EVENT(glTexBufferRange##suffix,                                                             \
             (GLenum t, GLenum fmt, GLuint id, GLintptr offset, GLsizeiptr size),                  \
             (t, fmt, id, offset, size), recordGL(0x21c, t, fmt, id, int64_t(offset), int64_t(size)))
TEX_BUFFER_EVENTS()
TEX_BUFFER_EVENTS(EXT)
TEX_BUFFER_EVENTS(OES)
#undef TEX_BUFFER_EVENTS
// Only scalar glGetTexLevelParameter outputs use this wire layout. Cube maps
// are queried by face. Buffer and multisample textures have a single level.
static bool textureLevelQuery(GLenum t, GLint level, GLenum pname) {
    const bool face = t >= GL_TEXTURE_CUBE_MAP_POSITIVE_X && t <= GL_TEXTURE_CUBE_MAP_NEGATIVE_Z;
    const bool single = t == GL_TEXTURE_BUFFER || t == GL_TEXTURE_2D_MULTISAMPLE ||
                        t == GL_TEXTURE_2D_MULTISAMPLE_ARRAY;
    if ((!single && !face && t != GL_TEXTURE_2D && t != GL_TEXTURE_3D &&
         t != GL_TEXTURE_2D_ARRAY && t != GL_TEXTURE_CUBE_MAP_ARRAY) ||
        level < 0 || level > (single ? 0 : 14))
        return false;
    return pname == GL_TEXTURE_SAMPLES || pname == GL_TEXTURE_FIXED_SAMPLE_LOCATIONS ||
           pname == GL_TEXTURE_WIDTH || pname == GL_TEXTURE_HEIGHT || pname == GL_TEXTURE_DEPTH ||
           pname == GL_TEXTURE_INTERNAL_FORMAT || pname == GL_TEXTURE_COMPRESSED ||
           (pname >= GL_TEXTURE_RED_SIZE && pname <= GL_TEXTURE_ALPHA_SIZE) ||
           pname == GL_TEXTURE_DEPTH_SIZE || pname == GL_TEXTURE_STENCIL_SIZE ||
           pname == GL_TEXTURE_SHARED_SIZE ||
           (pname >= GL_TEXTURE_RED_TYPE && pname <= GL_TEXTURE_ALPHA_TYPE) ||
           pname == GL_TEXTURE_DEPTH_TYPE || pname == GL_TEXTURE_BUFFER_DATA_STORE_BINDING ||
           pname == GL_TEXTURE_BUFFER_OFFSET || pname == GL_TEXTURE_BUFFER_SIZE;
}
template <class T>
static void recordTextureLevel(unsigned op, GLenum t, GLint level, GLenum pname, const T *value) {
    if (!commands() || !textureLevelQuery(t, level, pname))
        return;
    if (!value) {
        event(0xffffffffu);
        return;
    }
    Packet packet(op, t, level, pname, token, noErrors);
    packet.blob(value, 1, sizeof(T));
}
GL_EVENT(glGetTexLevelParameterfv, (GLenum t, GLint level, GLenum pname, GLfloat *value),
         (t, level, pname, value), recordTextureLevel(0x10c, t, level, pname, value))
GL_EVENT(glGetTexLevelParameteriv, (GLenum t, GLint level, GLenum pname, GLint *value),
         (t, level, pname, value), recordTextureLevel(0x10d, t, level, pname, value))
// These ES2 state queries return one enum. Keep the original output bits
// and pair them with the application's next glGetError, without polling GL.
template <class T>
static void textureQuery(unsigned op, GLenum target, GLenum pname, const T *value) {
    if (!commands() || !std::getenv("MTK_GLES_TEXTURE_QUERY"))
        return;
    if (!value || awaitingProbeError ||
        (target != GL_TEXTURE_2D && target != GL_TEXTURE_CUBE_MAP) ||
        (pname != GL_TEXTURE_WRAP_S && pname != GL_TEXTURE_WRAP_T &&
         pname != GL_TEXTURE_MAG_FILTER && pname != GL_TEXTURE_MIN_FILTER)) {
        event(0x105u);
        return;
    }
    event(0x11bu, op, target, pname, *value);
    awaitingProbeError = true;
}
GL_EVENT(glGetTexParameterfv, (GLenum t, GLenum pname, GLfloat *value),
         (t, pname, value), textureQuery(0x48, t, pname, value))
GL_EVENT(glGetTexParameteriv, (GLenum t, GLenum pname, GLint *value),
         (t, pname, value), textureQuery(0x49, t, pname, value))
// Only the API under test is followed by glGetError. Setup can use
// other upload APIs without a query, so leave their packets alone.
static bool textureProbe(const char *name) {
    const char *api = std::getenv("MTK_GLES_TEXTURE_PROBE");
    return api && !std::strcmp(name, api) && commands();
}
template <class... Args>
static void textureProbeCall(unsigned op, Args... args) {
    event(0x110u, op, args...);
    awaitingProbeError = true;
}
template <class... Args>
static void rejectedUpload(unsigned op, const void *data, Args... args) {
    // Rejected calls do not establish any readable client span. Keep
    // unpack-buffer offsets, which are never host pointers.
    if (data && !state(GL_PIXEL_UNPACK_BUFFER_BINDING)) {
        event(0xffffffffu);
        return;
    }
    textureProbeCall(op, args..., uint64_t(data));
}
GL_EVENT(glTexStorage2D, (GLenum t, GLsizei levels, GLenum fmt, GLsizei w, GLsizei h),
         (t, levels, fmt, w, h),
         if (textureProbe("texstorage2d")) textureProbeCall(0x21e, t, levels, fmt, w, h);
         else if (t == GL_TEXTURE_2D && !trackStorage2D(t, levels, w, h)) event(0xffffffffu);
         else recordGL(0x21e, t, levels, fmt, w, h))
GL_EVENT(glTexStorage2DMultisample,
         (GLenum t, GLsizei samples, GLenum fmt, GLsizei w, GLsizei h, GLboolean fixed),
         (t, samples, fmt, w, h, fixed), recordGL(0x133, t, samples, fmt, w, h, uint32_t(fixed)))
// Only dEQP's negative parameter probes promise an immediate glGetError.
// Do not intercept the subsequent valid LOD and border-color resets.
template <class T>
static bool texParameterProbe(GLuint op, GLenum t, GLenum key, const T *value) {
    if (!commands() || !std::getenv("MTK_GLES_TEXPARAM_PROBE"))
        return false;
    const bool scalar = op == 0x6a || op == 0x6c;
    const bool ms = t == GL_TEXTURE_2D_MULTISAMPLE || t == GL_TEXTURE_2D_MULTISAMPLE_ARRAY;
    if (!ms && t != GL_NONE && t != GL_TEXTURE_2D)
        return false;
    if (!ms && t != GL_NONE && (key == GL_TEXTURE_MIN_LOD || key == GL_TEXTURE_MAX_LOD ||
                                  (key == GL_TEXTURE_BORDER_COLOR && !scalar)))
        return false;
    if (!value) {
        event(0xffffffffu);
        return true;
    }
    // A rejected target/pname need not supply any readable client storage.
    // In particular, a multisample border probe need not point at four values.
    uint32_t bits = 0;
    if (scalar || (t != GL_NONE && key != GL_NONE && key != GL_TEXTURE_BORDER_COLOR)) {
        if (!scalar && !(key == GL_DEPTH_STENCIL_TEXTURE_MODE || key == GL_TEXTURE_COMPARE_MODE ||
                         key == GL_TEXTURE_COMPARE_FUNC || key == GL_TEXTURE_MAG_FILTER ||
                         key == GL_TEXTURE_MIN_FILTER || key == GL_TEXTURE_WRAP_S ||
                         key == GL_TEXTURE_WRAP_T || key == GL_TEXTURE_WRAP_R ||
                         key == GL_TEXTURE_MIN_LOD || key == GL_TEXTURE_MAX_LOD ||
                         key == GL_TEXTURE_BASE_LEVEL || key == GL_TEXTURE_MAX_LEVEL ||
                         (key >= GL_TEXTURE_SWIZZLE_R && key <= GL_TEXTURE_SWIZZLE_A) ||
                         key == 0x8a48)) // GL_TEXTURE_SRGB_DECODE_EXT
            return false;
        static_assert(sizeof(T) == sizeof(bits));
        std::memcpy(&bits, value, sizeof(bits));
    }
    if (t == GL_TEXTURE_2D && key && key != GL_TEXTURE_BORDER_COLOR) {
        const uint32_t invalid = (op == 0x6a || op == 0x6b) ? 0xbf800000u : // -1.0f
                                 (op == 0x21a ? 0x1100u : UINT32_MAX);
        if (bits != invalid)
            return false;
    }
    if (ms && ((key >= GL_TEXTURE_SWIZZLE_R && key <= GL_TEXTURE_SWIZZLE_A) ||
               key == GL_TEXTURE_MAX_LEVEL || (key == GL_TEXTURE_BASE_LEVEL && !bits)))
        return false;
    event(0x10fu, op, t, key, bits);
    awaitingProbeError = true;
    return true;
}
GL_EVENT(glTexParameteri, (GLenum t, GLenum key, GLint val), (t, key, val),
         if (!texParameterProbe(0x6c, t, key, &val) && (textureBound || graphics))
             recordGL(0x6c, t, key, val))
GL_EVENT(glTexParameterf, (GLenum t, GLenum key, GLfloat val), (t, key, val),
         if (!texParameterProbe(0x6a, t, key, &val)) recordGL(0x6a, t, key, val))
#define PARAM_VECTOR(name, type, op)                                                               \
    GL_EVENT(name, (GLenum t, GLenum key, const type *val), (t, key, val),                         \
             texParameterProbe(op, t, key, val))
PARAM_VECTOR(glTexParameterfv, GLfloat, 0x6b)
PARAM_VECTOR(glTexParameteriv, GLint, 0x6d)
PARAM_VECTOR(glTexParameterIiv, GLint, 0x219)
PARAM_VECTOR(glTexParameterIuiv, GLuint, 0x21a)
PARAM_VECTOR(glTexParameterIivEXT, GLint, 0x219)
PARAM_VECTOR(glTexParameterIuivEXT, GLuint, 0x21a)
PARAM_VECTOR(glTexParameterIivOES, GLint, 0x219)
PARAM_VECTOR(glTexParameterIuivOES, GLuint, 0x21a)
#undef PARAM_VECTOR
GL_EVENT(glBindImageTexture,
         (GLuint unit, GLuint tex, GLint level, GLboolean layered, GLint layer, GLenum access,
          GLenum format),
         (unit, tex, level, layered, layer, access, format),
         if (tex) recordGL(0xf7, unit, tex, level, GLuint(layered), layer, access, format))
GL_EVENT(glGenFramebuffers, (GLsizei n, GLuint *ids), (n, ids), names(0x32, n, ids, true))
GL_EVENT(glDeleteFramebuffers, (GLsizei n, const GLuint *ids), (n, ids),
         for (GLsizei i = 0; ids && i < n; ++i) attachments2D.erase(ids[i]);
         names(0x1d, n, ids, false))
GL_EVENT(glBindFramebuffer, (GLenum t, GLuint id), (t, id),
         if (!id && (t == GL_INVALID_INDEX || t == GL_RENDERBUFFER)) {
             Packet(4, t, id, uint64_t(1), uint32_t(GL_INVALID_ENUM));
             return;
         }
         if (id || framebufferBound || graphics) recordGL(4, t, id);
         framebufferBound = id != 0)
extern "C" GLenum GL_APIENTRY glCheckFramebufferStatus(GLenum target) {
    GLenum result = gl<decltype(&glCheckFramebufferStatus)>("glCheckFramebufferStatus")(target);
    if (commands() && !result && (target == GL_INVALID_INDEX || target == GL_RENDERBUFFER))
        Packet(14, target, uint64_t(1), uint32_t(GL_INVALID_ENUM), result);
    else if (commands() && result && framebufferBound)
        Packet(14, target, noErrors, result);
    return result;
}
void recordTextureAttachment(GLenum target, GLenum slot, GLuint tex, GLint level,
                             const GLenum *kind = nullptr) {
    const GLuint tracked = kind && *kind != GL_TEXTURE_2D ? 0 : tex;
    if (!commands()) {
        attach2D(target, slot, tracked);
        return;
    }
    GLenum error = attachmentError(target, slot);
    if (!error && tex) {
        const bool face = kind && *kind >= GL_TEXTURE_CUBE_MAP_POSITIVE_X &&
                          *kind <= GL_TEXTURE_CUBE_MAP_NEGATIVE_Z;
        const auto bound = textureTargets.find(tex);
        if (kind && (*kind == GL_INVALID_INDEX || *kind == GL_NONE))
            error = GL_INVALID_ENUM;
        else if (!gl<decltype(&glIsTexture)>("glIsTexture")(tex))
            error = kind ? GL_INVALID_OPERATION : GL_INVALID_VALUE;
        else if (bound != textureTargets.end() &&
                 (kind ? bound->second != (face ? GL_TEXTURE_CUBE_MAP : *kind)
                       : bound->second == GL_TEXTURE_BUFFER))
            error = GL_INVALID_OPERATION;
        else if (level < 0)
            error = GL_INVALID_VALUE;
        else if (kind && level > 0) {
            const int limit = state(face ? GL_MAX_CUBE_MAP_TEXTURE_SIZE : GL_MAX_TEXTURE_SIZE);
            if (*kind == GL_TEXTURE_2D_MULTISAMPLE || level >= 31 || !(limit >> level))
                error = GL_INVALID_VALUE;
        }
    }
    Packet packet(kind ? 0x2f : 0x1af, target, slot);
    if (kind) packet.append(*kind);
    packet.fields(tex, level, uint64_t(error != GL_NO_ERROR));
    if (error)
        packet.append(error);
    else
        attach2D(target, slot, tracked);
}
GL_EVENT(glFramebufferTexture2D, (GLenum t, GLenum attach, GLenum tgt, GLuint tex, GLint level),
         (t, attach, tgt, tex, level), recordTextureAttachment(t, attach, tex, level, &tgt))
void recordReadBuffer(GLenum src) {
    if (!commands())
        return;
    // Keep the application's GL error pending. The read and draw bindings
    // may differ, and an out-of-range attachment is still a valid enum.
    GLenum error = GL_NO_ERROR;
    if (src == GL_BACK) {
        if (state(GL_READ_FRAMEBUFFER_BINDING))
            error = GL_INVALID_OPERATION;
    } else if (src >= GL_COLOR_ATTACHMENT0 && src <= GL_COLOR_ATTACHMENT31) {
        if (!state(GL_READ_FRAMEBUFFER_BINDING) ||
            GLint(src - GL_COLOR_ATTACHMENT0) >= state(GL_MAX_COLOR_ATTACHMENTS))
            error = GL_INVALID_OPERATION;
    } else if (src != GL_NONE) {
        error = GL_INVALID_ENUM;
    }
    if (error)
        Packet(0xd3, src, uint64_t(1), error);
    // Read probes can select GL_NONE or an unattached slot before a draw.
    else if (graphics || state(GL_READ_FRAMEBUFFER_BINDING))
        recordGL(0xd3, src);
}
GL_EVENT(glReadBuffer, (GLenum src), (src), recordReadBuffer(src))
GL_EVENT(glReadPixels, (GLint x, GLint y, GLsizei w, GLsizei h, GLenum fmt, GLenum type, void *dst),
         (x, y, w, h, fmt, type, dst), recordRead(x, y, w, h, fmt, type, dst))
GL_EVENT(glBlendColor, (GLfloat a, GLfloat b, GLfloat c, GLfloat d), (a, b, c, d), recordGL(7, a, b, c, d))
GL_EVENT(glBlendEquation, (GLenum a), (a), recordRaster(8, a == UINT32_MAX, a))
GL_EVENT(glBlendEquationSeparate, (GLenum a, GLenum b), (a, b),
         recordRaster(9, a == UINT32_MAX || b == UINT32_MAX, a, b))
GL_EVENT(glBlendFunc, (GLenum a, GLenum b), (a, b),
         recordRaster(10, a == UINT32_MAX || b == UINT32_MAX, a, b))
GL_EVENT(glBlendFuncSeparate, (GLenum a, GLenum b, GLenum c, GLenum d), (a, b, c, d),
         recordRaster(11, a == UINT32_MAX || b == UINT32_MAX || c == UINT32_MAX || d == UINT32_MAX,
                      a, b, c, d))
GL_EVENT(glBlendBarrier, (), (), recordGL(0x13a))
GL_EVENT(glBlendBarrierKHR, (), (), recordGL(0x13a))

// All three spellings share draw-buffer state. Forward the requested entry
// point, but emit core packets. PVRCarbon 0.17 records glEnableiOES
// and then rejects that opcode as unimplemented during playback.
// Keep setters before the first draw and in order with the global setters.
static bool drawBufferIndex(GLuint index, GLenum target = GL_BLEND) {
    if (!commands())
        return false;
    const GLint limit = state(GL_MAX_DRAW_BUFFERS);
    if (target != GL_BLEND || limit <= 0 || index >= GLuint(limit)) {
        event(0xffffffffu);
        return false;
    }
    return true;
}
#define INDEXED_EVENT(name, decl, args, code)                                                      \
    GL_EVENT(name, decl, args, code)                                                               \
    GL_EVENT(name##EXT, decl, args, code)                                                          \
    GL_EVENT(name##OES, decl, args, code)
INDEXED_EVENT(glEnablei, (GLenum target, GLuint i), (target, i),
              if (i == UINT32_MAX && std::getenv("MTK_GLES_STATE_PROBE"))
                  rejectedState(0x148, target, i);
              else if (drawBufferIndex(i, target)) recordGL(0x148, target, i))
INDEXED_EVENT(glDisablei, (GLenum target, GLuint i), (target, i),
              if (i == UINT32_MAX && std::getenv("MTK_GLES_STATE_PROBE"))
                  rejectedState(0x144, target, i);
              else if (drawBufferIndex(i, target)) recordGL(0x144, target, i))
template <class... Args>
static void indexedBlend(uint32_t op, GLuint index, Args... args) {
    if (fragmentProbe() && (((args == UINT32_MAX) || ...) || index >= GLuint(state(GL_MAX_DRAW_BUFFERS))))
        recordRaster(op, true, index, args...);
    else if (drawBufferIndex(index))
        recordGL(op, index, args...);
}
INDEXED_EVENT(glBlendEquationi, (GLuint i, GLenum mode), (i, mode),
              indexedBlend(0x13c, i, mode))
INDEXED_EVENT(glBlendEquationSeparatei, (GLuint i, GLenum rgb, GLenum alpha), (i, rgb, alpha),
              indexedBlend(0x13b, i, rgb, alpha))
INDEXED_EVENT(glBlendFunci, (GLuint i, GLenum src, GLenum dst), (i, src, dst),
              indexedBlend(0x13e, i, src, dst))
INDEXED_EVENT(glBlendFuncSeparatei, (GLuint i, GLenum sr, GLenum dr, GLenum sa, GLenum da),
              (i, sr, dr, sa, da), indexedBlend(0x13d, i, sr, dr, sa, da))
INDEXED_EVENT(glColorMaski, (GLuint i, GLboolean r, GLboolean g, GLboolean b, GLboolean a),
              (i, r, g, b, a), if (drawBufferIndex(i)) {
                  const uint32_t mask = uint32_t(r) | (uint32_t(g) << 8) |
                                        (uint32_t(b) << 16) | (uint32_t(a) << 24);
                  recordGL(0x13f, i, mask);
              })
#undef INDEXED_EVENT

GL_EVENT(glClipControlEXT, (GLenum origin, GLenum depth), (origin, depth),
         recordGL(0x18b, origin, depth))
// Forward the requested entry point, then serialize the equivalent ES 3.2
// core command. Carbon 0.17 records EXT but cannot replay its own EXT opcode.
#define COPY_IMAGE_EVENT(name)                                                                     \
    GL_EVENT(name, (GLuint src, GLenum srcTarget, GLint srcLevel, GLint sx, GLint sy, GLint sz,   \
                    GLuint dst, GLenum dstTarget, GLint dstLevel, GLint dx, GLint dy, GLint dz,   \
                    GLsizei w, GLsizei h, GLsizei d),                                              \
             (src, srcTarget, srcLevel, sx, sy, sz, dst, dstTarget, dstLevel, dx, dy, dz, w, h, d), \
             if (commands() && std::getenv("MTK_GLES_COPY_PROBE")) {                              \
                 event(0x10cu, src, srcTarget, srcLevel, sx, sy, sz,                              \
                       dst, dstTarget, dstLevel, dx, dy, dz, w, h, d);                            \
                 awaitingProbeError = true;                                                       \
             } else recordGL(0x140, src, srcTarget, srcLevel, sx, sy, sz,                          \
                             dst, dstTarget, dstLevel, dx, dy, dz, w, h, d))
COPY_IMAGE_EVENT(glCopyImageSubData)
COPY_IMAGE_EVENT(glCopyImageSubDataEXT)
COPY_IMAGE_EVENT(glCopyImageSubDataOES)
#undef COPY_IMAGE_EVENT
GL_EVENT(glCullFace, (GLenum a), (a), recordRaster(27, a == UINT32_MAX, a))
GL_EVENT(glFrontFace, (GLenum a), (a), recordRaster(48, a == UINT32_MAX, a))
GL_EVENT(glGenerateMipmap, (GLenum a), (a),
         if (commands() && std::getenv("MTK_GLES_MIPMAP_PROBE")) {
             event(0x10du, a);
             awaitingProbeError = true;
         } else recordGL(53, a))
GL_EVENT(glPatchParameteri, (GLenum a, GLint b), (a, b), recordGL(0x212, a, b))
GL_EVENT(glPatchParameteriEXT, (GLenum a, GLint b), (a, b), recordGL(0x212, a, b))
GL_EVENT(glPatchParameteriOES, (GLenum a, GLint b), (a, b), recordGL(0x212, a, b))
GL_EVENT(glPixelStorei, (GLenum a, GLint b), (a, b), if (commands()) {
    const bool alignment = a == GL_PACK_ALIGNMENT || a == GL_UNPACK_ALIGNMENT;
    const bool offset = a == GL_PACK_ROW_LENGTH || a == GL_PACK_SKIP_ROWS ||
                        a == GL_PACK_SKIP_PIXELS || a == GL_UNPACK_ROW_LENGTH ||
                        a == GL_UNPACK_SKIP_ROWS || a == GL_UNPACK_SKIP_PIXELS ||
                        a == GL_UNPACK_IMAGE_HEIGHT || a == GL_UNPACK_SKIP_IMAGES;
    if (a == GL_NONE)
        Packet(90, a, b, uint64_t(1), uint32_t(GL_INVALID_ENUM));
    else if ((alignment && b != 1 && b != 2 && b != 4 && b != 8) || (offset && b < 0))
        Packet(90, a, b, uint64_t(1), uint32_t(GL_INVALID_VALUE));
    else recordGL(90, a, b);
})
GL_EVENT(glPolygonOffset, (GLfloat a, GLfloat b), (a, b), recordGL(91, a, b))
GL_EVENT(glStencilFuncSeparate, (GLenum a, GLenum b, GLint c, GLuint d), (a, b, c, d),
         recordRaster(100, a == UINT32_MAX || b == UINT32_MAX, a, b, c, d))
GL_EVENT(glStencilMaskSeparate, (GLenum a, GLuint b), (a, b), recordRaster(102, a == UINT32_MAX, a, b))
GL_EVENT(glStencilOpSeparate, (GLenum a, GLenum b, GLenum c, GLenum d), (a, b, c, d),
         recordRaster(104, a == UINT32_MAX || b == UINT32_MAX || c == UINT32_MAX || d == UINT32_MAX,
                      a, b, c, d))
GL_EVENT(glUniform2f, (GLint a, GLfloat b, GLfloat c), (a, b, c), recordUniform(115, a, b, c))
GL_EVENT(glUniform2i, (GLint a, GLint b, GLint c), (a, b, c), recordUniform(117, a, b, c))
GL_EVENT(glUniform3f, (GLint a, GLfloat b, GLfloat c, GLfloat d), (a, b, c, d), recordUniform(119, a, b, c, d))
GL_EVENT(glUniform3i, (GLint a, GLint b, GLint c, GLint d), (a, b, c, d), recordUniform(121, a, b, c, d))
GL_EVENT(glUniform4i, (GLint a, GLint b, GLint c, GLint d, GLint e), (a, b, c, d, e), recordUniform(125, a, b, c, d, e))
// Do not consume the application's glGetError or copy client bytes for a
// rejected upload. A null pointer with an unpack buffer bound is offset zero.
static GLenum compressedImage2DError(GLenum t, GLint level, GLenum fmt, GLsizei w,
                                     GLsizei h, GLint border, GLsizei size, bool pbo) {
    const bool face = t >= GL_TEXTURE_CUBE_MAP_POSITIVE_X && t <= GL_TEXTURE_CUBE_MAP_NEGATIVE_Z;
    if ((!face && t != GL_TEXTURE_2D) || fmt == GL_NONE || fmt == GL_RGBA || fmt == GL_RGBA32F)
        return GL_INVALID_ENUM;
    const GLint limit = state(face ? GL_MAX_CUBE_MAP_TEXTURE_SIZE : GL_MAX_TEXTURE_SIZE);
    if (level < 0 || level >= 31 || !(limit >> level) || w < 0 || h < 0 ||
        w > (limit >> level) || h > (limit >> level) || (face && w != h) || border || size < 0)
        return GL_INVALID_VALUE;
    if (fmt >= 0x9270 && fmt <= 0x9279) { // EAC / ETC2
        const int block = fmt == 0x9272 || fmt == 0x9273 || fmt >= 0x9278 ? 16 : 8;
        if (((int64_t(w) + 3) / 4) * ((int64_t(h) + 3) / 4) * block != size)
            return GL_INVALID_VALUE;
    } else if ((fmt >= 0x93b0 && fmt <= 0x93bd) || (fmt >= 0x93d0 && fmt <= 0x93dd)) {
        // Every ASTC footprint stores a 1x1 image in one 16-byte block.
        if (size % 16 || (w == 1 && h == 1 && size != 16))
            return GL_INVALID_VALUE;
    }
    if (pbo) {
        GLint capacity = 0, active = 0;
        auto get = gl<decltype(&glGetBufferParameteriv)>("glGetBufferParameteriv");
        get(GL_PIXEL_UNPACK_BUFFER, GL_BUFFER_SIZE, &capacity);
        get(GL_PIXEL_UNPACK_BUFFER, GL_BUFFER_MAPPED, &active);
        if (active || size > capacity) return GL_INVALID_OPERATION;
    }
    return GL_NO_ERROR;
}
GL_EVENT(glCompressedTexImage2D,
         (GLenum t, GLint level, GLenum fmt, GLsizei w, GLsizei h, GLint border,
          GLsizei size, const void *p),
         (t, level, fmt, w, h, border, size, p),
         if (commands()) {
             const bool pbo = state(GL_PIXEL_UNPACK_BUFFER_BINDING) != 0;
             const GLenum error = compressedImage2DError(t, level, fmt, w, h, border, size, pbo);
             if (!p && error)
                 Packet(21, t, level, fmt, w, h, border, size, uint64_t(0), uint64_t(1), error);
             else if (!p && !pbo && fmt >= 0x9270 && fmt <= 0x9279 &&
                      ((!w && !h && !size) || textureProbe("compressedtexsubimage2d")))
                 Packet(21, t, level, fmt, w, h, border, size, uint64_t(0), noErrors);
             else if (error || !p || size <= 0 || size_t(size) > maxBuffer || pbo)
                 event(0xffffffffu);
             else {
                 Packet record(21, t, level, fmt, w, h, border, size, token);
                 record.blob(p, size);
                 record.append(noErrors);
             }
         })

GL_EVENT(glLineWidth, (GLfloat width), (width), recordRaster(88, width <= 0.f, width))
GL_EVENT(glGenSamplers, (GLsizei n, GLuint *p), (n,p),
         if (shaderProbe() && n == -1 && p) rejectShaderCall(174, uint32_t(n), 1);
         else names(174,n,p,true))
GL_EVENT(glDeleteSamplers, (GLsizei n, const GLuint *p), (n,p),
         if (shaderProbe() && n == -1 && !p) rejectShaderCall(160, uint32_t(n));
         else names(160,n,p,false))
GL_EVENT(glBindSampler, (GLuint unit, GLuint sampler), (unit,sampler),
         if (shaderProbe() && sampler && (unit >= GLuint(state(GL_MAX_COMBINED_TEXTURE_IMAGE_UNITS)) ||
                                         !gl<decltype(&glIsSampler)>("glIsSampler")(sampler)))
             rejectShaderCall(146, unit, sampler);
         else recordGL(146,unit,sampler))

// Preserve the parameter bits, including floating-point enums. The only
// four-component negative vector in this suite is a zero border color.
template <class T>
static void samplerParameterProbe(unsigned op, GLuint id, GLenum key, const T *values) {
    if (!values || (key == GL_TEXTURE_BORDER_COLOR && (op == 0x217 || op == 0x218) &&
                    (values[0] || values[1] || values[2] || values[3]))) {
        event(0xffffffffu);
        return;
    }
    uint32_t bits;
    std::memcpy(&bits, values, sizeof bits);
    rejectShaderCall(op, id, key, bits);
}
GL_EVENT(glSamplerParameteri, (GLuint id, GLenum key, GLint value), (id,key,value),
         if (shaderProbe()) samplerParameterProbe(216,id,key,&value);
         else recordGL(216,id,key,value))
GL_EVENT(glSamplerParameterf, (GLuint id, GLenum key, GLfloat value), (id,key,value),
         if (shaderProbe()) samplerParameterProbe(214,id,key,&value);
         else recordGL(214,id,key,value))
#define SAMPLER_PARAMETER_PROBES(suffix, type, getOp, setOp)                                       \
    GL_EVENT(glGetSamplerParameter##suffix, (GLuint id, GLenum key, type *p), (id,key,p),          \
             if (shaderProbe() && p) rejectShaderCall(getOp, id, key);                             \
             else event(0xffffffffu))                                                             \
    GL_EVENT(glSamplerParameter##suffix, (GLuint id, GLenum key, const type *p), (id,key,p),       \
             if (shaderProbe()) samplerParameterProbe(setOp, id, key, p);                          \
             else event(0xffffffffu))
SAMPLER_PARAMETER_PROBES(fv, GLfloat, 0xbe, 0xd7)
SAMPLER_PARAMETER_PROBES(iv, GLint, 0xbf, 0xd9)
SAMPLER_PARAMETER_PROBES(Iiv, GLint, 0x213, 0x217)
SAMPLER_PARAMETER_PROBES(Iuiv, GLuint, 0x214, 0x218)
SAMPLER_PARAMETER_PROBES(IivEXT, GLint, 0x213, 0x217)
SAMPLER_PARAMETER_PROBES(IuivEXT, GLuint, 0x214, 0x218)
SAMPLER_PARAMETER_PROBES(IivOES, GLint, 0x213, 0x217)
SAMPLER_PARAMETER_PROBES(IuivOES, GLuint, 0x214, 0x218)
#undef SAMPLER_PARAMETER_PROBES
GL_EVENT(glFramebufferParameteri, (GLenum target, GLenum pname, GLint param),
         (target, pname, param), recordGL(0x100, target, pname, param))
GL_EVENT(glFramebufferTexture, (GLenum t, GLenum a, GLuint tex, GLint level),
         (t, a, tex, level), recordTextureAttachment(t, a, tex, level))
GL_EVENT(glFramebufferTextureEXT, (GLenum t, GLenum a, GLuint tex, GLint level),
         (t, a, tex, level), recordTextureAttachment(t, a, tex, level))
GL_EVENT(glFramebufferTextureOES, (GLenum t, GLenum a, GLuint tex, GLint level),
         (t, a, tex, level), recordTextureAttachment(t, a, tex, level))
static GLenum layerAttachmentError(GLenum target, GLenum slot, GLuint tex, GLint level, GLint layer) {
    GLenum error = attachmentError(target, slot);
    if (error || !tex) return error;
    if (!gl<decltype(&glIsTexture)>("glIsTexture")(tex)) return GL_INVALID_OPERATION;
    const auto bound = textureTargets.find(tex);
    if (bound == textureTargets.end()) return GL_NO_ERROR;
    const GLenum kind = bound->second;
    const bool volume = kind == GL_TEXTURE_3D;
    if (!volume && kind != GL_TEXTURE_2D_ARRAY && kind != GL_TEXTURE_2D_MULTISAMPLE_ARRAY &&
        kind != GL_TEXTURE_CUBE_MAP_ARRAY)
        return GL_INVALID_OPERATION;
    if (layer < 0 || layer >= state(volume ? GL_MAX_3D_TEXTURE_SIZE : GL_MAX_ARRAY_TEXTURE_LAYERS))
        return GL_INVALID_VALUE;
    if (level == 0) return GL_NO_ERROR;
    if (level < 0 || level >= 31 || kind == GL_TEXTURE_2D_MULTISAMPLE_ARRAY)
        return GL_INVALID_VALUE;
    const GLenum limit = volume ? GL_MAX_3D_TEXTURE_SIZE :
                         kind == GL_TEXTURE_CUBE_MAP_ARRAY ? GL_MAX_CUBE_MAP_TEXTURE_SIZE : GL_MAX_TEXTURE_SIZE;
    return state(limit) >> level ? GL_NO_ERROR : GL_INVALID_VALUE;
}
GL_EVENT(glFramebufferTextureLayer, (GLenum t, GLenum a, GLuint tex, GLint level, GLint layer),
         (t,a,tex,level,layer), {
             GLenum error = commands() ? layerAttachmentError(t, a, tex, level, layer) : GL_NO_ERROR;
             if (error)
                 Packet(0xac, t, a, tex, level, layer, uint64_t(1), error);
             else {
                 attach2D(t, a, tex);
                 recordGL(0xac, t, a, tex, level, layer);
             }
         })
GL_EVENT(glTexStorage3D, (GLenum t, GLsizei levels, GLenum fmt, GLsizei w, GLsizei h, GLsizei d),
         (t, levels, fmt, w, h, d),
         if (textureProbe("texstorage3d")) textureProbeCall(0xdc, t, levels, fmt, w, h, d);
         else if (t == GL_TEXTURE_2D_ARRAY && !trackStorage2D(t, levels, w, h)) event(0xffffffffu);
         else recordGL(220, t, levels, fmt, w, h, d))
GL_EVENT(glTexStorage3DEXT, (GLenum t, GLsizei levels, GLenum fmt, GLsizei w, GLsizei h, GLsizei d),
         (t, levels, fmt, w, h, d),
         if (textureProbe("texstorage3d")) textureProbeCall(0x21f, t, levels, fmt, w, h, d);
         else if (t == GL_TEXTURE_2D_ARRAY && !trackStorage2D(t, levels, w, h)) event(0xffffffffu);
         else recordGL(0x21f, t, levels, fmt, w, h, d))
// PVRCarbon 0.17 plays the ES 3.2 core packet but rejects its own OES
// packet (0x325). Both entry points have the same target and arguments.
GL_EVENT(glTexStorage3DMultisample,
         (GLenum t, GLsizei samples, GLenum fmt, GLsizei w, GLsizei h, GLsizei d, GLboolean fixed),
         (t, samples, fmt, w, h, d, fixed), recordGL(0x165, t, samples, fmt, w, h, d, uint32_t(fixed)))
GL_EVENT(glTexStorage3DMultisampleOES,
         (GLenum t, GLsizei samples, GLenum fmt, GLsizei w, GLsizei h, GLsizei d, GLboolean fixed),
         (t, samples, fmt, w, h, d, fixed), recordGL(0x165, t, samples, fmt, w, h, d, uint32_t(fixed)))
// A negative count has no array elements. Pair it and the begin/end probes
// with the application's own error check without clearing any driver state.
static void queryProbe(GLuint op, GLuint a, GLuint b = 0) {
    event(0x115u, op, a, b);
    awaitingProbeError = true;
}
GL_EVENT(glGenQueries, (GLsizei n, GLuint *ids), (n, ids),
         if (fragmentProbe() && n == -1 && ids) queryProbe(0xad, uint32_t(n), 1);
         else names(0xad, n, ids, true))
GL_EVENT(glDeleteQueries, (GLsizei n, const GLuint *ids), (n, ids),
         if (fragmentProbe() && n == -1) queryProbe(0x9f, uint32_t(n));
         else names(0x9f, n, ids, false))
GL_EVENT(glBeginQuery, (GLenum target, GLuint id), (target, id),
         if (fragmentProbe()) queryProbe(0x8e, target, id);
         else recordGL(0x8e, target, id))
GL_EVENT(glEndQuery, (GLenum target), (target),
         if (fragmentProbe()) queryProbe(0xa8, target);
         else recordGL(0xa8, target))
GL_EVENT(glGetQueryObjectuiv, (GLuint id, GLenum pname, GLuint *out), (id, pname, out),
         if (commands() && out && pname == GL_QUERY_RESULT)
             Packet(0xbc, id, pname, token, noErrors, uint64_t(1), *out))
static bool feedbackProbe() {
    return shaderProbe() && std::getenv("MTK_GLES_FEEDBACK_PROBE");
}
GL_EVENT(glGenTransformFeedbacks, (GLsizei n, GLuint *ids), (n, ids),
         if (feedbackProbe() && n == -1 && ids) rejectShaderCall(0xaf, uint32_t(n), 1);
         else names(0xaf, n, ids, true))
GL_EVENT(glDeleteTransformFeedbacks, (GLsizei n, const GLuint *ids), (n, ids),
         if (feedbackProbe() && n == -1 && ids) rejectShaderCall(0xa2, uint32_t(n));
         else if (feedbackProbe() && n == 2 && ids && state(GL_TRANSFORM_FEEDBACK_ACTIVE) &&
                  GLuint(state(GL_TRANSFORM_FEEDBACK_BINDING)) == ids[0])
             rejectShaderCall(0xa2, 2, ids[0], ids[1]);
         else names(0xa2, n, ids, false))
GL_EVENT(glBindTransformFeedback, (GLenum target, GLuint id), (target, id),
         if (feedbackProbe() && (target != GL_TRANSFORM_FEEDBACK ||
                                (id && !gl<decltype(&glIsTransformFeedback)>("glIsTransformFeedback")(id)) ||
                                (state(GL_TRANSFORM_FEEDBACK_ACTIVE) && !state(GL_TRANSFORM_FEEDBACK_PAUSED))))
             rejectShaderCall(0x93, target, id);
         else recordGL(0x93, target, id))

// A failed state change leaves the previous state intact. Sample it before
// dispatch, without consuming the GL error subsequently queried by dEQP.
static bool invalidFeedbackState(unsigned op, GLenum mode) {
    const bool active = state(GL_TRANSFORM_FEEDBACK_ACTIVE);
    if (op == 0xa9) return !active;
    if (op == 0xd0) return !active || state(GL_TRANSFORM_FEEDBACK_PAUSED);
    if (op == 0xd5) return !active || !state(GL_TRANSFORM_FEEDBACK_PAUSED);
    if (active || mode == 0xffffffffu) return true;
    GLuint program = state(GL_CURRENT_PROGRAM);
    if (!program) return true;
    GLint count = 0, buffer = 0;
    gl<decltype(&glGetProgramiv)>("glGetProgramiv")(program, GL_TRANSFORM_FEEDBACK_VARYINGS, &count);
    gl<decltype(&glGetIntegeri_v)>("glGetIntegeri_v")(GL_TRANSFORM_FEEDBACK_BUFFER_BINDING, 0, &buffer);
    return !count || !buffer;
}
#define FEEDBACK_CHANGE(name, op)                                                                  \
    extern "C" void GL_APIENTRY name() {                                                           \
        const bool rejected = feedbackProbe() && invalidFeedbackState(op, 0);                       \
        gl<decltype(&name)>(#name)();                                                               \
        if (rejected) rejectShaderCall(op, 0);                                                     \
        else recordGL(op);                                                                         \
    }
FEEDBACK_CHANGE(glPauseTransformFeedback, 0xd0)
FEEDBACK_CHANGE(glResumeTransformFeedback, 0xd5)
FEEDBACK_CHANGE(glEndTransformFeedback, 0xa9)
#undef FEEDBACK_CHANGE
extern "C" void GL_APIENTRY glBeginTransformFeedback(GLenum mode) {
    const bool rejected = feedbackProbe() && invalidFeedbackState(0x8f, mode);
    gl<decltype(&glBeginTransformFeedback)>("glBeginTransformFeedback")(mode);
    if (rejected) rejectShaderCall(0x8f, mode);
    else recordGL(0x8f, mode);
}
GL_EVENT(glGetTransformFeedbackVarying,
         (GLuint program, GLuint index, GLsizei capacity, GLsizei *length, GLsizei *size, GLenum *type, GLchar *name),
         (program,index,capacity,length,size,type,name),
         if (feedbackProbe() && capacity == 32 && length && size && type && name)
             rejectShaderCall(0xc2, program, index, capacity);
         else if (feedbackProbe()) event(0xffffffffu))
GL_EVENT(glTransformFeedbackVaryings,
         (GLuint prg, GLsizei n, const GLchar *const *varyings, GLenum mode),
         (prg,n,varyings,mode), if (commands()) {
             if (!varyings && !n && mode == GL_INTERLEAVED_ATTRIBS) {
                 Packet(0xde, prg, n, uint64_t(0), mode, noErrors);
                 return;
             }
             // Counts out of range do not describe readable client storage.
             if (n < 0 || (mode == GL_SEPARATE_ATTRIBS && n > state(GL_MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS))) {
                 if (feedbackProbe() && varyings) rejectShaderCall(0xde, prg, uint32_t(n), mode);
                 else event(0xffffffffu);
                 return;
             }
             if (!varyings || n < 1 || n > 128) { event(0xffffffffu); return; }
             if (feedbackProbe() && (!mode || !gl<decltype(&glIsProgram)>("glIsProgram")(prg))) {
                 if (n == 1 && varyings[0] && !std::strcmp(varyings[0], "gl_Position"))
                     rejectShaderCall(0xde, prg, 1, mode);
                 else event(0xffffffffu);
                 return;
             }
             Packet rec(222,prg,n,token,uint64_t(n));
             for (int i=0;i<n;++i) {
                 rec.append(token);
                 rec.blob(varyings[i],std::strlen(varyings[i]));
             }
             rec.fields(mode,noErrors);
         })
GL_EVENT(glDrawBuffers, (GLsizei n, const GLenum *p), (n, p), if (commands()) {
    // An out-of-range count makes the array irrelevant. Never use that
    // signed count as a byte length or dereference the client's pointer.
    if (n < 0 || n > state(GL_MAX_DRAW_BUFFERS)) {
        Packet(0xa5, n, uint64_t(0), uint64_t(1), uint32_t(GL_INVALID_VALUE));
        return;
    }
    if (n > 32 || (n && !p)) { event(0xffffffffu); return; }
    Packet rec(0xa5, n, n ? token : 0);
    if (n)
        rec.blob(p, n, sizeof(GLenum));
    const bool fbo = state(GL_DRAW_FRAMEBUFFER_BINDING) != 0;
    GLenum error = GL_NO_ERROR;
    for (GLsizei i = 0; i < n; ++i) {
        if (p[i] == GL_NONE) continue;
        if (p[i] != GL_BACK && (p[i] < GL_COLOR_ATTACHMENT0 || p[i] >= GL_COLOR_ATTACHMENT0 + 32)) {
            error = GL_INVALID_ENUM;
            break;
        }
        if (fbo ? p[i] != GL_COLOR_ATTACHMENT0 + GLenum(i) : (n != 1 || p[i] != GL_BACK))
            error = GL_INVALID_OPERATION;
    }
    if (error) rec.fields(uint64_t(1), error);
    else rec.append(noErrors);
})
static GLenum GL_APIENTRY probeGetError() {
    GLenum error = gl<decltype(&glGetError)>("glGetError")();
    if (awaitingProbeError) {
        event(0x10au, error);
        awaitingProbeError = false;
    } else if (checkStateLimit) {
        checkStateLimit = false;
        if (error) event(0x105u);
        else Packet(0x3c, noErrors, error);
    } else if (commands() && std::getenv("MTK_GLES_TEXTURE_QUERY")) {
        // Texture setters and bindings in these positive tests also have
        // explicit error checks. Do not serialize a failed setter as valid.
        if (error) event(0x105u);
        else Packet(0x3c, noErrors, error);
    }
    return error;
}
GL_EVENT(glBlitFramebuffer,(GLint ax,GLint ay,GLint bx,GLint by,GLint cx,GLint cy,GLint dx,GLint dy,
                            GLbitfield mask, GLenum filter),
         (ax,ay,bx,by,cx,cy,dx,dy,mask,filter),
         if (commands() && std::getenv("MTK_GLES_BLIT_PROBE")) {
             event(0x109u, ax,ay,bx,by,cx,cy,dx,dy,mask,filter);
             awaitingProbeError = true;
         } else recordGL(149,ax,ay,bx,by,cx,cy,dx,dy,mask,filter))
GL_EVENT(glRenderbufferStorageMultisample,
         (GLenum t, GLsizei samples, GLenum fmt, GLsizei w, GLsizei h),
         (t,samples,fmt,w,h), if (commands()) {
             // Preserve the application's pending error. GL_SAMPLES is
             // reported in descending order for each renderable format.
             GLenum error = GL_NO_ERROR;
             if (t != GL_RENDERBUFFER || fmt == GL_INVALID_INDEX)
                 error = GL_INVALID_ENUM;
             else if (samples < 0 || w < 0 || h < 0 || std::max(w, h) > state(GL_MAX_RENDERBUFFER_SIZE))
                 error = GL_INVALID_VALUE;
             else if (samples > 0) {
                 GLint limit = 0;
                 gl<decltype(&glGetInternalformativ)>("glGetInternalformativ")(
                     t, fmt, GL_SAMPLES, 1, &limit);
                 if (samples > limit) error = GL_INVALID_OPERATION;
             }
             if (error) Packet(0xd4, t, samples, fmt, w, h, uint64_t(1), error);
             else recordGL(0xd4, t, samples, fmt, w, h);
         })
GL_EVENT(glCompressedTexSubImage2D,
         (GLenum t, GLint level, GLint x, GLint y, GLsizei w, GLsizei h, GLenum fmt,
          GLsizei size, const void *p),
         (t,level,x,y,w,h,fmt,size,p), if(commands()) {
             if (textureProbe("compressedtexsubimage2d"))
                 rejectedUpload(0x16, p, t, level, x, y, w, h, fmt, size);
             else if (state(GL_PIXEL_UNPACK_BUFFER_BINDING)) {
                 Packet rec(22,t,level,x,y,w,h,fmt,size,uint64_t(p));
                 if (p) rec.append(uint64_t(0));
                 rec.append(noErrors);
             } else if (!p || size <= 0 || size_t(size)>maxBuffer)
                 event(0xffffffffu);
             else {
                 Packet rec(22,t,level,x,y,w,h,fmt,size,token);
                 rec.blob(p,size);
                 rec.append(noErrors);
             }
         })
// Compressed uploads supply their byte count for all slices, independent
// of the unpack alignment used by uncompressed texture data.
static void compressedTexture3D(GLenum target, GLint level, GLint x, GLint y, GLint z,
                                GLsizei w, GLsizei h, GLsizei d, GLint border, GLenum format,
                                GLsizei size, const void *data, bool subImage) {
    if (!commands())
        return;
    const bool pbo = state(GL_PIXEL_UNPACK_BUFFER_BINDING) != 0;
    if (textureProbe(subImage ? "compressedtexsubimage3d" : "compressedteximage3d")) {
        if (subImage)
            rejectedUpload(0x9c, data, target, level, x, y, z, w, h, d, format, size);
        else {
            // A non-square cube array is rejected before reading pixels.
            if (target == GL_TEXTURE_CUBE_MAP_ARRAY && w != h && !pbo)
                data = nullptr;
            rejectedUpload(0x9b, data, target, level, format, w, h, d, border, size);
        }
        return;
    }
    if ((target != GL_TEXTURE_3D && target != GL_TEXTURE_2D_ARRAY &&
         target != GL_TEXTURE_CUBE_MAP_ARRAY) || level < 0 || border || x < 0 || y < 0 || z < 0 ||
        w < 0 || h < 0 || d < 0 || w > 8192 || h > 8192 || d > 2048 ||
        size < 0 || size_t(size) > maxBuffer || (!pbo && !data && subImage && size)) {
        event(0xffffffffu);
        return;
    }
    Packet packet(subImage ? 0x9c : 0x9b, target, level);
    if (subImage)
        packet.fields(x, y, z, w, h, d, format);
    else
        packet.fields(format, w, h, d, border);
    packet.fields(size, pbo ? uint64_t(data) : data ? token : uint64_t(0));
    if (data)
        packet.blob(data, pbo ? 0 : size);
    packet.append(noErrors);
}
GL_EVENT(glCompressedTexImage3D,
         (GLenum t, GLint level, GLenum fmt, GLsizei w, GLsizei h, GLsizei d, GLint border,
          GLsizei size, const void *p),
         (t, level, fmt, w, h, d, border, size, p),
         compressedTexture3D(t, level, 0, 0, 0, w, h, d, border, fmt, size, p, false))
GL_EVENT(glCompressedTexSubImage3D,
         (GLenum t, GLint level, GLint x, GLint y, GLint z, GLsizei w, GLsizei h, GLsizei d,
          GLenum fmt, GLsizei size, const void *p),
         (t, level, x, y, z, w, h, d, fmt, size, p),
         compressedTexture3D(t, level, x, y, z, w, h, d, 0, fmt, size, p, true))
// The pointer in 3D texture packets is either an offset into the unpack
// buffer or a presence flag followed by all slices of the client upload.
static void texture3D(GLenum target, GLint level, GLint internal, GLint x, GLint y, GLint z,
                      GLsizei w, GLsizei h, GLsizei d, GLint border, GLenum fmt, GLenum type,
                      const void *data, bool subImage) {
    if (!commands())
        return;
    // dEQP also resets the default textures to zero-sized RGBA levels
    // without checking each one. Those are ordinary valid uploads.
    const bool reset = (target == GL_TEXTURE_3D || target == GL_TEXTURE_2D_ARRAY) &&
                       !level && !w && !h && !d && !border && !data &&
                       internal == GL_RGBA && fmt == GL_RGBA && type == GL_UNSIGNED_BYTE;
    if (!reset && textureProbe(subImage ? "texsubimage3d" : "teximage3d")) {
        if (subImage)
            rejectedUpload(0xdd, data, target, level, x, y, z, w, h, d, fmt, type);
        else
            rejectedUpload(0xda, data, target, level, internal, w, h, d, border, fmt, type);
        return;
    }
    const bool cubeArray = target == GL_TEXTURE_CUBE_MAP_ARRAY;
    if ((target != GL_TEXTURE_3D && target != GL_TEXTURE_2D_ARRAY && !cubeArray) ||
        (cubeArray && !subImage && (w != h || d % 6)) || level < 0 || border ||
        w < 0 || h < 0 || d < 0 || w > 8192 || h > 8192 || d > 2048 ||
        size_t(w) * h * d > maxBuffer) {
        event(0xffffffffu);
        return;
    }
    const bool pbo = state(GL_PIXEL_UNPACK_BUFFER_BINDING) != 0;
    size_t bytes = 0;
    if (!pbo && w && h && d && (subImage || data)) {
        bytes = pixelBytes(w, h, fmt, type, d);
        if (!data || !bytes || state(GL_UNPACK_ROW_LENGTH) || state(GL_UNPACK_SKIP_ROWS) ||
            state(GL_UNPACK_SKIP_PIXELS) || state(GL_UNPACK_IMAGE_HEIGHT) ||
            state(GL_UNPACK_SKIP_IMAGES)) {
            event(0xffffffffu);
            return;
        }
    }
    Packet packet(subImage ? 0xdd : 0xda, target, level);
    if (subImage)
        packet.fields(x, y, z, w, h, d);
    else
        packet.fields(internal, w, h, d, border);
    packet.fields(fmt, type, pbo ? uint64_t(data) : data ? token : uint64_t(0));
    if (data) {
        if (bytes)
            packet.blob(data, bytes);
        else
            packet.append(uint64_t(0));
    }
    packet.append(noErrors);
}
// These are framebuffer transfers. Keep the rectangle and destination in
// the command stream, never the source pixels or an extra readback frame.
GL_EVENT(glCopyTexImage2D,
         (GLenum t, GLint level, GLenum fmt, GLint x, GLint y, GLsizei w, GLsizei h, GLint border),
         (t, level, fmt, x, y, w, h, border),
         if (textureProbe("copyteximage2d")) {
             textureProbeCall(0x17, t, level, fmt, x, y, w, h, border);
         } else {
             if (t == GL_TEXTURE_2D && !border && level >= 0 && level <= 14 && w > 0 && h > 0) {
                 GLuint id = state(GL_TEXTURE_BINDING_2D);
                 if (id) (*texture2D(id))[level] = (Level2D{w, h});
             }
             recordGL(0x17, t, level, fmt, x, y, w, h, border);
         })
GL_EVENT(glCopyTexSubImage2D,
         (GLenum t, GLint level, GLint dx, GLint dy, GLint x, GLint y, GLsizei w, GLsizei h),
         (t, level, dx, dy, x, y, w, h),
         if (textureProbe("copytexsubimage2d"))
             textureProbeCall(0x18, t, level, dx, dy, x, y, w, h);
         else recordGL(0x18, t, level, dx, dy, x, y, w, h))
GL_EVENT(glCopyTexSubImage3D,
         (GLenum t, GLint level, GLint x, GLint y, GLint z, GLint sx, GLint sy, GLsizei w, GLsizei h),
         (t, level, x, y, z, sx, sy, w, h),
         if (textureProbe("copytexsubimage3d"))
             textureProbeCall(0x9e, t, level, x, y, z, sx, sy, w, h))
GL_EVENT(glTexImage3D,
         (GLenum t, GLint level, GLint internal, GLsizei w, GLsizei h, GLsizei d, GLint border,
          GLenum fmt, GLenum type, const void *p),
         (t, level, internal, w, h, d, border, fmt, type, p),
         texture3D(t, level, internal, 0, 0, 0, w, h, d, border, fmt, type, p, false))
GL_EVENT(glTexSubImage3D,
         (GLenum t, GLint level, GLint x, GLint y, GLint z, GLsizei w, GLsizei h, GLsizei d,
          GLenum fmt, GLenum type, const void *p),
         (t, level, x, y, z, w, h, d, fmt, type, p),
         texture3D(t, level, 0, x, y, z, w, h, d, 0, fmt, type, p, true))
GL_EVENT(glActiveTexture, (GLenum t), (t), if (commands() && GLenum(state(GL_ACTIVE_TEXTURE)) != t) {
             Packet(0, t, uint64_t(1), uint32_t(GL_INVALID_ENUM));
         } else if (graphics) {
             recordGL(0, t);
             activeTexture = t;
         })
#undef GL_EVENT

extern "C" EGLBoolean EGLAPIENTRY eglSwapBuffers(EGLDisplay d, EGLSurface s) {
    if (dirty || !justRead)
        shot(false);
    justRead = false;
    return host<decltype(&eglSwapBuffers)>("eglSwapBuffers")(d, s);
}

#include "gles_state_blocks.inc"
#include "gles_state_query.inc"
#include "gles_vertex_queries.inc"
#include "gles_state_shader.inc"

extern "C" Proc EGLAPIENTRY eglGetProcAddress(const char *name) {
    auto fn = host<decltype(&eglGetProcAddress)>("eglGetProcAddress")(name);
    if (!fn)
        return nullptr;
#define HOOK(f)                                                                                    \
    if (!std::strcmp(name, #f))                                                                    \
    return reinterpret_cast<Proc>(f)
    if (const char *probe = std::getenv("MTK_GLES_STATE_PROBE")) {
        if (auto proc = activeQueryHook(probe, name)) return proc;
        if (auto proc = stateHook(name, probe)) return proc;
        if (auto proc = stateShaderHook(name)) return proc;
        if (auto proc = vertexStateHook(name, probe)) return proc;
        if (auto proc = stateQueryHook(name, probe)) return proc;
    }
    HOOK(eglGetConfigs);
    HOOK(eglChooseConfig);
    HOOK(eglSwapBuffers);
    HOOK(glBlendColor);
    HOOK(glBlendEquation);
    HOOK(glBlendEquationSeparate);
    HOOK(glBlendFunc);
    HOOK(glBlendFuncSeparate);
    HOOK(glBlendBarrier);
    HOOK(glBlendBarrierKHR);
#define HOOK_INDEXED(f) HOOK(f); HOOK(f##EXT); HOOK(f##OES)
    HOOK_INDEXED(glEnablei);
    HOOK_INDEXED(glDisablei);
    HOOK_INDEXED(glBlendEquationi);
    HOOK_INDEXED(glBlendEquationSeparatei);
    HOOK_INDEXED(glBlendFunci);
    HOOK_INDEXED(glBlendFuncSeparatei);
    HOOK_INDEXED(glColorMaski);
#undef HOOK_INDEXED
    HOOK(glClipControlEXT);
    HOOK(glCopyImageSubData);
    HOOK(glCopyImageSubDataEXT);
    HOOK(glCopyImageSubDataOES);
    HOOK(glCullFace);
    HOOK(glFrontFace);
    HOOK(glGenerateMipmap);
    HOOK(glPatchParameteri);
    HOOK(glPatchParameteriEXT);
    HOOK(glPatchParameteriOES);
    HOOK(glPixelStorei);
    HOOK(glPolygonOffset);
    HOOK(glStencilFuncSeparate);
    HOOK(glStencilMaskSeparate);
    HOOK(glStencilOpSeparate);
    HOOK(glTexParameterf);
    HOOK(glUniform2f);
    HOOK(glUniform2i);
    HOOK(glUniform3f);
    HOOK(glUniform3i);
    HOOK(glUniform4i);
    HOOK(glCompressedTexImage2D);
    HOOK(glCompressedTexImage3D);
    HOOK(glCompressedTexSubImage3D);
    HOOK(glLineWidth);
    HOOK(glGenSamplers);
    HOOK(glDeleteSamplers);
    HOOK(glBindSampler);
    HOOK(glSamplerParameteri);
    HOOK(glSamplerParameterf);
    if (std::getenv("MTK_GLES_SHADER_PROBE")) {
        HOOK(glGetSamplerParameterfv);
        HOOK(glGetSamplerParameteriv);
        HOOK(glGetSamplerParameterIiv);
        HOOK(glGetSamplerParameterIuiv);
        HOOK(glGetSamplerParameterIivEXT);
        HOOK(glGetSamplerParameterIuivEXT);
        HOOK(glGetSamplerParameterIivOES);
        HOOK(glGetSamplerParameterIuivOES);
        HOOK(glSamplerParameterfv);
        HOOK(glSamplerParameteriv);
        HOOK(glSamplerParameterIiv);
        HOOK(glSamplerParameterIuiv);
        HOOK(glSamplerParameterIivEXT);
        HOOK(glSamplerParameterIuivEXT);
        HOOK(glSamplerParameterIivOES);
        HOOK(glSamplerParameterIuivOES);
    }
    HOOK(glFramebufferParameteri);
    HOOK(glFramebufferTexture);
    HOOK(glFramebufferTextureEXT);
    HOOK(glFramebufferTextureOES);
    HOOK(glFramebufferTextureLayer);
    HOOK(glTexStorage3D);
    HOOK(glTexStorage3DEXT);
    HOOK(glTexStorage3DMultisample);
    HOOK(glTexStorage3DMultisampleOES);
    HOOK(glGenQueries);
    HOOK(glDeleteQueries);
    HOOK(glBeginQuery);
    HOOK(glEndQuery);
    HOOK(glGetQueryObjectuiv);
    HOOK(glGenTransformFeedbacks);
    HOOK(glDeleteTransformFeedbacks);
    HOOK(glBindTransformFeedback);
    HOOK(glPauseTransformFeedback);
    HOOK(glResumeTransformFeedback);
    HOOK(glBeginTransformFeedback);
    HOOK(glEndTransformFeedback);
    HOOK(glTransformFeedbackVaryings);
    if (std::getenv("MTK_GLES_FEEDBACK_PROBE")) HOOK(glGetTransformFeedbackVarying);
    HOOK(glDrawBuffers);
    HOOK(glBlitFramebuffer);
    if (!std::strcmp(name, "glGetError") &&
        (std::getenv("MTK_GLES_BLIT_PROBE") || std::getenv("MTK_GLES_COPY_PROBE") ||
         std::getenv("MTK_GLES_TEXPARAM_PROBE") || std::getenv("MTK_GLES_TEXTURE_PROBE") ||
         std::getenv("MTK_GLES_MIPMAP_PROBE") || std::getenv("MTK_GLES_GEOMETRY_PROBE") ||
         std::getenv("MTK_GLES_INDIRECT_PROBE") || std::getenv("MTK_GLES_SHADER_PROBE") ||
         std::getenv("MTK_GLES_UNIFORM_PROBE") || std::getenv("MTK_GLES_FRAGMENT_PROBE") ||
         std::getenv("MTK_GLES_STATE_PROBE") || std::getenv("MTK_GLES_VERTEX_PROBE") ||
         std::getenv("MTK_GLES_TEXTURE_QUERY")))
        return reinterpret_cast<Proc>(probeGetError);
    HOOK(glRenderbufferStorageMultisample);
    HOOK(glCompressedTexSubImage2D);
    HOOK(glCopyTexImage2D);
    HOOK(glCopyTexSubImage2D);
    if (textureProbe("copytexsubimage3d")) {
        HOOK(glCopyTexSubImage3D);
    }
    HOOK(glTexImage3D);
    HOOK(glTexSubImage3D);
    HOOK(glActiveTexture);
    HOOK(glTexImage2D);
    HOOK(glGenRenderbuffers);
    HOOK(glDeleteRenderbuffers);
    HOOK(glBindRenderbuffer);
    HOOK(glRenderbufferStorage);
    if (std::getenv("MTK_GLES_RBO_QUERY")) {
        HOOK(glGetRenderbufferParameteriv);
    }
    HOOK(glFramebufferRenderbuffer);
    HOOK(glClear);
    HOOK(glClearBufferfi);
    HOOK(glClearBufferfv);
    HOOK(glClearBufferiv);
    HOOK(glClearBufferuiv);
    HOOK(glClearColor);
    HOOK(glColorMask);
    HOOK(glEnable);
    HOOK(glDisable);
    HOOK(glViewport);
    HOOK(glScissor);

    if (std::getenv("MTK_GLES_ATTRIB_QUERY")) {
        HOOK(glGetVertexAttribfv);
        HOOK(glGetVertexAttribiv);
    }
    HOOK(glEnableVertexAttribArray);
    HOOK(glDisableVertexAttribArray);
    HOOK(glVertexAttribPointer);
    HOOK(glVertexAttribIPointer);
    HOOK(glBindVertexBuffer);
    HOOK(glVertexAttribBinding);
    HOOK(glVertexAttribFormat);
    HOOK(glVertexAttribIFormat);
    HOOK(glVertexBindingDivisor);
    HOOK(glVertexAttribI4i);
    HOOK(glVertexAttribI4ui);
    HOOK(glVertexAttribI4iv);
    HOOK(glVertexAttribI4uiv);
    HOOK(glVertexAttrib1f);
    HOOK(glVertexAttrib2f);
    HOOK(glVertexAttrib3f);
    HOOK(glVertexAttrib4f);
    HOOK(glVertexAttrib1fv);
    HOOK(glVertexAttrib2fv);
    HOOK(glVertexAttrib3fv);
    HOOK(glVertexAttrib4fv);
    HOOK(glVertexAttribDivisor);
    HOOK(glUniform1f);
    HOOK(glUniform1i);
    HOOK(glUniform4f);
    HOOK(glClearDepthf);
    HOOK(glClearStencil);
    HOOK(glDepthFunc);
    HOOK(glDepthMask);
    HOOK(glDepthRangef);
    HOOK(glSampleCoverage);
    HOOK(glMinSampleShading);
    HOOK(glMinSampleShadingOES);
    HOOK(glStencilMask);
    HOOK(glStencilFunc);
    HOOK(glStencilOp);
    HOOK(glBindVertexArray);
    HOOK(glBindVertexArrayOES);
    HOOK(glGenVertexArrays);
    HOOK(glGenVertexArraysOES);
    HOOK(glDeleteVertexArrays);
    HOOK(glDeleteVertexArraysOES);
    HOOK(glDrawRangeElements);
    HOOK(glBufferSubData);
    HOOK(glCopyBufferSubData);
    if (uniformQueryProbe()) {
        HOOK(glGetUniformLocation);
        HOOK(glGetUniformfv);
        HOOK(glGetUniformiv);
        HOOK(glGetUniformuiv);
        if (!std::strcmp(name, "glGetnUniformfvKHR") || !std::strcmp(name, "glGetnUniformfvEXT"))
            return reinterpret_cast<Proc>(glGetnUniformfv);
        if (!std::strcmp(name, "glGetnUniformivKHR") || !std::strcmp(name, "glGetnUniformivEXT"))
            return reinterpret_cast<Proc>(glGetnUniformiv);
        if (!std::strcmp(name, "glGetnUniformuivKHR"))
            return reinterpret_cast<Proc>(glGetnUniformuiv);
        HOOK(glGetnUniformfv);
        HOOK(glGetnUniformiv);
        HOOK(glGetnUniformuiv);
    }
    if (std::getenv("MTK_GLES_LOCATION_PROBE")) {
        HOOK(glGetAttribLocation);
    }
    if (std::getenv("MTK_GLES_LOCATION_PROBE") || std::getenv("MTK_GLES_UNIFORM_PROBE")) {
        HOOK(glGetUniformLocation);
    }
    HOOK(glBindAttribLocation);
    HOOK(glDrawArrays);
    HOOK(glDrawElements);
    HOOK(glDrawArraysIndirect);
    HOOK(glDrawElementsIndirect);
    HOOK(glDrawArraysInstanced);
    HOOK(glDrawElementsInstanced);
    HOOK(glDrawElementsBaseVertex);
    HOOK(glDrawElementsBaseVertexEXT);
    HOOK(glDrawElementsBaseVertexOES);
    HOOK(glDrawElementsInstancedBaseVertex);
    HOOK(glDrawElementsInstancedBaseVertexOES);
    HOOK(glDrawElementsInstancedBaseVertexEXT);
    HOOK(glDrawRangeElementsBaseVertex);
    HOOK(glDrawRangeElementsBaseVertexOES);
    HOOK(glDrawRangeElementsBaseVertexEXT);
    HOOK(glCreateProgram);
    HOOK(glCreateShader);
    HOOK(glShaderSource);
    if (std::getenv("MTK_GLES_SHADER_PROBE")) {
        HOOK(glShaderBinary);
        HOOK(glGetProgramBinary);
        HOOK(glProgramBinary);
        HOOK(glValidateProgram);
    }
    HOOK(glCompileShader);
    HOOK(glProgramParameteri);
    HOOK(glCreateShaderProgramv);
    if (std::getenv("MTK_GLES_FRAGMENT_PROBE")) {
        HOOK(glFenceSync);
        HOOK(glWaitSync);
        HOOK(glClientWaitSync);
        HOOK(glDeleteSync);
    }
    HOOK(glGenProgramPipelines);
    HOOK(glDeleteProgramPipelines);
    HOOK(glBindProgramPipeline);
    HOOK(glUseProgramStages);
    HOOK(glActiveShaderProgram);
    HOOK(glValidateProgramPipeline);
    HOOK(glLinkProgram);
    HOOK(glBufferData);
    HOOK(glGetBufferParameteriv);
    HOOK(glGetBufferParameteri64v);
    HOOK(glFlushMappedBufferRange);
    HOOK(glMapBufferRange);
    HOOK(glUnmapBuffer);
    HOOK(glDispatchCompute);
    HOOK(glTexSubImage2D);
    HOOK(glAttachShader);
    HOOK(glDetachShader);
    HOOK(glUseProgram);
    HOOK(glDeleteShader);
    HOOK(glDeleteProgram);
    HOOK(glGenBuffers);
    HOOK(glDeleteBuffers);
    HOOK(glBindBuffer);
    HOOK(glBindBufferBase);
    HOOK(glDispatchComputeIndirect);
    HOOK(glBindBufferRange);
    HOOK(glUniform1fv);
    HOOK(glUniform2fv);
    HOOK(glUniform3fv);
    HOOK(glUniform4fv);
    HOOK(glUniform1iv);
    HOOK(glUniform2iv);
    HOOK(glUniform3iv);
    HOOK(glUniform4iv);
    HOOK(glUniform1uiv);
    HOOK(glUniform2uiv);
    HOOK(glUniform3uiv);
    HOOK(glUniform4uiv);
    HOOK(glUniformMatrix2fv);
    HOOK(glUniformMatrix3fv);
    HOOK(glUniformMatrix4fv);
    HOOK(glUniformMatrix2x3fv);
    HOOK(glUniformMatrix2x4fv);
    HOOK(glUniformMatrix3x2fv);
    HOOK(glUniformMatrix3x4fv);
    HOOK(glUniformMatrix4x2fv);
    HOOK(glUniformMatrix4x3fv);
    HOOK(glUniform1ui);
    HOOK(glUniform2ui);
    HOOK(glUniform3ui);
    HOOK(glUniform4ui);
    HOOK(glUniformBlockBinding);
#define HOOK_PROGRAM_UNIFORMS(suffix)                                                              \
    HOOK(glProgramUniform1##suffix); HOOK(glProgramUniform1##suffix##v);                           \
    HOOK(glProgramUniform2##suffix); HOOK(glProgramUniform2##suffix##v);                           \
    HOOK(glProgramUniform3##suffix); HOOK(glProgramUniform3##suffix##v);                           \
    HOOK(glProgramUniform4##suffix); HOOK(glProgramUniform4##suffix##v)
    HOOK_PROGRAM_UNIFORMS(f);
    HOOK_PROGRAM_UNIFORMS(i);
    HOOK_PROGRAM_UNIFORMS(ui);
#undef HOOK_PROGRAM_UNIFORMS
    HOOK(glProgramUniformMatrix2fv);
    HOOK(glProgramUniformMatrix2x3fv);
    HOOK(glProgramUniformMatrix2x4fv);
    HOOK(glProgramUniformMatrix3fv);
    HOOK(glProgramUniformMatrix3x2fv);
    HOOK(glProgramUniformMatrix3x4fv);
    HOOK(glProgramUniformMatrix4fv);
    HOOK(glProgramUniformMatrix4x2fv);
    HOOK(glProgramUniformMatrix4x3fv);
    HOOK(glMemoryBarrier);
    HOOK(glGenTextures);
    HOOK(glDeleteTextures);
    HOOK(glBindTexture);
    HOOK(glTexBuffer);
    HOOK(glTexBufferEXT);
    HOOK(glTexBufferOES);
    HOOK(glTexBufferRange);
    HOOK(glTexBufferRangeEXT);
    HOOK(glTexBufferRangeOES);
    HOOK(glGetTexLevelParameterfv);
    HOOK(glGetTexLevelParameteriv);
    if (std::getenv("MTK_GLES_TEXTURE_QUERY")) {
        HOOK(glGetTexParameterfv);
        HOOK(glGetTexParameteriv);
    }
    HOOK(glTexStorage2D);
    HOOK(glTexStorage2DMultisample);
    HOOK(glTexParameteri);
    if (std::getenv("MTK_GLES_TEXPARAM_PROBE")) {
        HOOK(glTexParameterfv);
        HOOK(glTexParameteriv);
        HOOK(glTexParameterIiv);
        HOOK(glTexParameterIuiv);
        HOOK(glTexParameterIivEXT);
        HOOK(glTexParameterIuivEXT);
        HOOK(glTexParameterIivOES);
        HOOK(glTexParameterIuivOES);
    }
    HOOK(glBindImageTexture);
    HOOK(glGenFramebuffers);
    HOOK(glDeleteFramebuffers);
    HOOK(glBindFramebuffer);
    HOOK(glCheckFramebufferStatus);
    HOOK(glFramebufferTexture2D);
    HOOK(glReadBuffer);
    HOOK(glReadPixels);
    if (!std::strcmp(name, "glUnmapBufferOES"))
        return reinterpret_cast<Proc>(glUnmapBuffer);
    if (!std::strcmp(name, "glTexStorage2DEXT"))
        return reinterpret_cast<Proc>(glTexStorage2D);
#undef HOOK
    return fn;
}
