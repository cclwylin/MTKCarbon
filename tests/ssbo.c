// GLES dEQP typed readback observer for single-threaded Mesa. The test binary
// resolves functions via EGL while the vendor player can load GLES directly.
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <GLES3/gl31.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef GL_TEXTURE_BUFFER
#define GL_TEXTURE_BUFFER 0x8C2A
#endif

static __eglMustCastToProperFunctionPointerType next(const char *name) {
    PFNEGLGETPROCADDRESSPROC lookup = dlsym(RTLD_NEXT, "eglGetProcAddress");
    if (!lookup)
        exit(EXIT_FAILURE);
    return lookup(name);
}

static void append(const void *pixels, size_t size, unsigned target,
                   GLint x, GLint y, GLsizei w, GLsizei h) {
    const char *path = getenv("WATCH_SSBO");
    if (!path || !size || !pixels)
        return;
    FILE *f = fopen(path, "ab");
    if (!f || fwrite(pixels, 1, size, f) != size || fclose(f))
        exit(EXIT_FAILURE);
    if (w)
        fprintf(stderr, "readback %04x %zu %d %d %d %d\n", target, size, x, y, w, h);
    else
        fprintf(stderr, "readback %04x %zu\n", target, size);
}

void *glMapBufferRange(GLenum target, GLintptr offset, GLsizeiptr length, GLbitfield access) {
    PFNGLMAPBUFFERRANGEPROC mapper = (PFNGLMAPBUFFERRANGEPROC)next("glMapBufferRange");
    void *p = mapper(target, offset, length, access);
    // dEQP's PBO tests map one image at offset zero, then read it again
    // into client memory. Keep that control separate from the mapped bytes.
    const char *pack = getenv("WATCH_PACK");
    if (pack && target == GL_PIXEL_PACK_BUFFER && (access & GL_MAP_READ_BIT)) {
        if (!p || offset || length <= 0)
            exit(EXIT_FAILURE);
        FILE *f = fopen(pack, "wbx");
        if (!f || fwrite(p, 1, (size_t)length, f) != (size_t)length || fclose(f))
            exit(EXIT_FAILURE);
    }
    // A mapped upload may have a full read before it as well as after it.
    // Log every map and copy only the read-only mappings.
    const char *state = getenv("WATCH_STATE_MAPS");
    const char *buffer_read = getenv("WATCH_BUFFER_READ");
    const int read_probe = buffer_read && !strcmp(buffer_read, "1");
    if (read_probe || (state && !strcmp(state, "1") &&
        (target == GL_ARRAY_BUFFER || target == GL_COPY_READ_BUFFER ||
         target == GL_TRANSFORM_FEEDBACK_BUFFER || target == GL_UNIFORM_BUFFER))) {
        GLint flags = -1;
        PFNGLGETBUFFERPARAMETERIVPROC query = (PFNGLGETBUFFERPARAMETERIVPROC)next("glGetBufferParameteriv");
        query(target, GL_BUFFER_ACCESS_FLAGS, &flags);
        if (!p || (GLbitfield)flags != access)
            exit(EXIT_FAILURE);
        if (read_probe) {
            const char *mode = getenv("MTK_GLES_BUFFER_UPLOAD");
            const int full = offset == 0 && length == 1019;
            const int partial = offset == 17 && length == 501;
            const int read = access == GL_MAP_READ_BIT && (full || partial);
            const int write = mode && access == GL_MAP_WRITE_BIT &&
                ((!strcmp(mode, "map_write") && full) || (!strcmp(mode, "map_write_partial") && partial));
            const int update = mode && access == (GL_MAP_READ_BIT | GL_MAP_WRITE_BIT) &&
                ((!strcmp(mode, "map_read_write") && full) || (!strcmp(mode, "map_read_write_partial") && partial));
            GLint start = -1, size = -1;
            query(target, GL_BUFFER_MAP_OFFSET, &start);
            query(target, GL_BUFFER_MAP_LENGTH, &size);
            if (start != offset || size != length || (!read && !write && !update))
                exit(EXIT_FAILURE);
        }
        fprintf(stderr, "mapped %04x %ld %ld %x\n", target, (long)offset, (long)length, flags);
        if (access == GL_MAP_READ_BIT) {
            if (!read_probe && (offset != 0 || length != 16))
                exit(EXIT_FAILURE);
            append(p, (size_t)length, target, 0, 0, 0, 0);
        }
    }
    // An image store can write through a texture buffer. Observe the actual
    // read-only mapping, never the upload or any bytes embedded in the trace.
    if (target == GL_TEXTURE_BUFFER && access == GL_MAP_READ_BIT && getenv("WATCH_SSBO")) {
        GLint flags = -1, start = -1, size = -1;
        PFNGLGETBUFFERPARAMETERIVPROC query = (PFNGLGETBUFFERPARAMETERIVPROC)next("glGetBufferParameteriv");
        query(target, GL_BUFFER_ACCESS_FLAGS, &flags);
        query(target, GL_BUFFER_MAP_OFFSET, &start);
        query(target, GL_BUFFER_MAP_LENGTH, &size);
        if (!p || offset < 0 || length <= 0 || flags != GL_MAP_READ_BIT ||
            start != offset || size != length)
            exit(EXIT_FAILURE);
        fprintf(stderr, "mapped %04x %d %d %x\n", target, start, size, flags);
        append(p, (size_t)length, target, 0, 0, 0, 0);
    }
    if ((target == GL_SHADER_STORAGE_BUFFER || target == GL_ATOMIC_COUNTER_BUFFER) &&
        (access & GL_MAP_READ_BIT) && length > 0)
        append(p, (size_t)length, target, 0, 0, 0, 0);
    return p;
}

void glReadPixels(GLint x, GLint y, GLsizei w, GLsizei h, GLenum format, GLenum type, void *p) {
    PFNGLREADPIXELSPROC read = (PFNGLREADPIXELSPROC)next("glReadPixels");
    read(x, y, w, h, format, type, p);
    const int normalized = format == GL_RGBA && type == GL_UNSIGNED_BYTE && getenv("WATCH_RGBA8");
    const int extent = normalized ? 4096 : 1024;
    if (!(normalized || (format == GL_RGBA && (type == GL_FLOAT || type == GL_UNSIGNED_SHORT)) ||
          (format == GL_RGBA_INTEGER && (type == GL_INT || type == GL_UNSIGNED_INT))) ||
        w <= 0 || h <= 0 || w > extent || h > extent || !p)
        return;
    // A PBO turns p into a byte offset, never a client-memory pointer.
    PFNGLGETINTEGERVPROC get = (PFNGLGETINTEGERVPROC)next("glGetIntegerv");
    GLint buffer = -1, length = -1, rows = -1, pixels = -1, alignment = 0;
    get(GL_PIXEL_PACK_BUFFER_BINDING, &buffer);
    if (buffer)
        return;
    // Negative probes leave the destination unchanged. Inspect the read
    // attachment without taking the application's pending GL error.
    if (!x && !y && w == 1 && h == 1 && type == GL_UNSIGNED_SHORT) {
        GLint fbo = 0, draw = 0, samples = 0, slot = 0;
        get(GL_READ_FRAMEBUFFER_BINDING, &fbo);
        if (fbo) {
            PFNGLCHECKFRAMEBUFFERSTATUSPROC status = (PFNGLCHECKFRAMEBUFFERSTATUSPROC)next("glCheckFramebufferStatus");
            if (status(GL_READ_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE)
                return;
            get(GL_DRAW_FRAMEBUFFER_BINDING, &draw);
            if (draw == fbo)
                get(GL_SAMPLE_BUFFERS, &samples);
            get(GL_READ_BUFFER, &slot);
            if (samples || slot == GL_NONE)
                return;
            PFNGLGETFRAMEBUFFERATTACHMENTPARAMETERIVPROC query =
                (PFNGLGETFRAMEBUFFERATTACHMENTPARAMETERIVPROC)next("glGetFramebufferAttachmentParameteriv");
            GLint kind = 0, preferred = 0, component = 0, bits = 0;
            query(GL_READ_FRAMEBUFFER, slot, GL_FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE, &kind);
            if (!kind)
                return;
            get(GL_IMPLEMENTATION_COLOR_READ_TYPE, &preferred);
            query(GL_READ_FRAMEBUFFER, slot, GL_FRAMEBUFFER_ATTACHMENT_COMPONENT_TYPE, &component);
            query(GL_READ_FRAMEBUFFER, slot, GL_FRAMEBUFFER_ATTACHMENT_RED_SIZE, &bits);
            if (preferred != GL_UNSIGNED_SHORT && (component != GL_UNSIGNED_NORMALIZED || bits != 16))
                return;
        }
    }
    get(GL_PACK_ROW_LENGTH, &length);
    get(GL_PACK_SKIP_ROWS, &rows);
    get(GL_PACK_SKIP_PIXELS, &pixels);
    get(GL_PACK_ALIGNMENT, &alignment);
    if (length < 0 || rows < 0 || pixels < 0 || (length && length < w) ||
        (alignment != 1 && alignment != 2 && alignment != 4 && alignment != 8))
        return;

    // Bound the last byte before pointer arithmetic. Skip pixels shifts the
    // origin of every row and does not reduce the number of columns read.
    const size_t limit = 64u << 20;
    const size_t bpp = normalized ? 4 : type == GL_UNSIGNED_SHORT ? 8 : 16;
    const size_t row = (size_t)w * bpp;
    const size_t pitch = length ? (size_t)length : (size_t)w;
    if (pitch > limit / bpp || (size_t)pixels > limit / bpp)
        return;
    const size_t stride = (pitch * bpp + alignment - 1) & ~(size_t)(alignment - 1);
    if ((size_t)rows > limit / stride)
        return;
    const size_t offset = (size_t)rows * stride + (size_t)pixels * bpp;
    if (offset > limit - row || (size_t)(h - 1) > (limit - offset - row) / stride)
        return;
    const unsigned char *src = (const unsigned char *)p + offset;
    // Keep the existing 8d99 marker for RGBA32UI compute regressions.
    const GLenum tag = normalized || type == GL_UNSIGNED_INT ? format : type;
    if (stride == row) {
        append(src, row * h, tag, x, y, w, h);
        return;
    }
    unsigned char *packed = malloc(row * h);
    if (!packed)
        exit(EXIT_FAILURE);
    for (int i = 0; i < h; ++i)
        memcpy(packed + i * row, src + i * stride, row);
    append(packed, row * h, tag, x, y, w, h);
    free(packed);
}

__eglMustCastToProperFunctionPointerType eglGetProcAddress(const char *name) {
    if (!strcmp(name, "glMapBufferRange") || !strcmp(name, "glMapBufferRangeEXT"))
        return (__eglMustCastToProperFunctionPointerType)glMapBufferRange;
    if (!strcmp(name, "glReadPixels"))
        return (__eglMustCastToProperFunctionPointerType)glReadPixels;
    return next(name);
}
