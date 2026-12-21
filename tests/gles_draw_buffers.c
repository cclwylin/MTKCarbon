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

void GL_APIENTRY glDrawBuffers(GLsizei n, const GLenum *bufs) {
    if (!draw)
        draw = (PFNGLDRAWBUFFERSPROC)dlsym(RTLD_NEXT, "glDrawBuffers");
    if (!draw)
        abort();
    if (n < 0 && bufs) {
        fprintf(stderr, "GLES debug probe: glDrawBuffers(%d) unused array set to NULL\n", n);
        bufs = NULL;
    }
    draw(n, bufs);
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
    return fn;
}
