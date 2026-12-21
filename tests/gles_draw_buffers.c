// GLES debug probes on Mesa pass a non-null, unused array for a negative
// count. Forward the same count to PVRCarbon with no array for that call.
// The driver must still report GL_INVALID_VALUE. No error query is consumed.
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <GLES3/gl31.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static PFNGLDRAWBUFFERSPROC draw;
static PFNGLINVALIDATEFRAMEBUFFERPROC invalidate;
static PFNGLINVALIDATESUBFRAMEBUFFERPROC invalidate_sub;

static const GLenum *attachments(const char *name, GLsizei count, const GLenum *values) {
    if (count < 0 && values) {
        fprintf(stderr, "GLES debug probe: %s(%d) unused array set to NULL\n", name, count);
        return NULL;
    }
    return values;
}

void GL_APIENTRY glInvalidateFramebuffer(GLenum target, GLsizei n, const GLenum *bufs) {
    if (!invalidate)
        invalidate = (PFNGLINVALIDATEFRAMEBUFFERPROC)dlsym(RTLD_NEXT, "glInvalidateFramebuffer");
    if (!invalidate)
        abort();
    invalidate(target, n, attachments("glInvalidateFramebuffer", n, bufs));
}

void GL_APIENTRY glInvalidateSubFramebuffer(GLenum target, GLsizei n, const GLenum *bufs,
                                           GLint x, GLint y, GLsizei width, GLsizei height) {
    if (!invalidate_sub)
        invalidate_sub = (PFNGLINVALIDATESUBFRAMEBUFFERPROC)dlsym(RTLD_NEXT, "glInvalidateSubFramebuffer");
    if (!invalidate_sub)
        abort();
    invalidate_sub(target, n, attachments("glInvalidateSubFramebuffer", n, bufs), x, y, width, height);
}

void GL_APIENTRY glDrawBuffers(GLsizei n, const GLenum *bufs) {
    if (!draw)
        draw = (PFNGLDRAWBUFFERSPROC)dlsym(RTLD_NEXT, "glDrawBuffers");
    if (!draw)
        abort();
    draw(n, attachments("glDrawBuffers", n, bufs));
}

__eglMustCastToProperFunctionPointerType EGLAPIENTRY eglGetProcAddress(const char *name) {
    PFNEGLGETPROCADDRESSPROC lookup = (PFNEGLGETPROCADDRESSPROC)dlsym(RTLD_NEXT, "eglGetProcAddress");
    if (!lookup)
        abort();
    __eglMustCastToProperFunctionPointerType fn = lookup(name);
    if (fn && !strcmp(name, "glDrawBuffers")) {
        draw = (PFNGLDRAWBUFFERSPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glDrawBuffers;
    }
    if (fn && !strcmp(name, "glInvalidateFramebuffer")) {
        invalidate = (PFNGLINVALIDATEFRAMEBUFFERPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glInvalidateFramebuffer;
    }
    if (fn && !strcmp(name, "glInvalidateSubFramebuffer")) {
        invalidate_sub = (PFNGLINVALIDATESUBFRAMEBUFFERPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glInvalidateSubFramebuffer;
    }
    return fn;
}
