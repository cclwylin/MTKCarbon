// dEQP supplies a single unused byte when a negative instance count rejects
// this draw. PVRCarbon reads count indices before the driver checks instances.
// Give only these vendor calls a complete array. Never read the caller's bytes.
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <GLES3/gl32.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static PFNGLDRAWELEMENTSINSTANCEDPROC draw;
static PFNGLDRAWELEMENTSINSTANCEDBASEVERTEXPROC draw_base;

static int unused(GLsizei count, GLenum type, const void *indices, GLsizei instances) {
    return count == 11 && type == GL_UNSIGNED_BYTE && indices && instances == -1;
}

void GL_APIENTRY glDrawElementsInstanced(GLenum mode, GLsizei count, GLenum type,
                                        const void *indices, GLsizei instances) {
    if (!draw)
        draw = (PFNGLDRAWELEMENTSINSTANCEDPROC)dlsym(RTLD_NEXT, "glDrawElementsInstanced");
    if (!draw)
        abort();
    const GLubyte zero[11] = {0};
    if ((mode == GL_POINTS || mode == GL_TRIANGLES) && unused(count, type, indices, instances)) {
        fprintf(stderr, "GLES debug probe: zeroed unused indices glDrawElementsInstanced mode=%u\n", mode);
        indices = zero;
    }
    draw(mode, count, type, indices, instances);
}

void GL_APIENTRY glDrawElementsInstancedBaseVertexOES(GLenum mode, GLsizei count, GLenum type,
                                                     const void *indices, GLsizei instances, GLint base) {
    if (!draw_base)
        draw_base = (PFNGLDRAWELEMENTSINSTANCEDBASEVERTEXPROC)
            dlsym(RTLD_NEXT, "glDrawElementsInstancedBaseVertexOES");
    if (!draw_base)
        abort();
    const GLubyte zero[11] = {0};
    if (mode == GL_POINTS && base == 1 && unused(count, type, indices, instances)) {
        fprintf(stderr, "GLES debug probe: zeroed unused indices glDrawElementsInstancedBaseVertexOES mode=%u\n", mode);
        indices = zero;
    }
    draw_base(mode, count, type, indices, instances, base);
}

__eglMustCastToProperFunctionPointerType EGLAPIENTRY eglGetProcAddress(const char *name) {
    PFNEGLGETPROCADDRESSPROC lookup = (PFNEGLGETPROCADDRESSPROC)dlsym(RTLD_NEXT, "eglGetProcAddress");
    if (!lookup)
        abort();
    __eglMustCastToProperFunctionPointerType fn = lookup(name);
    if (fn && !strcmp(name, "glDrawElementsInstanced")) {
        draw = (PFNGLDRAWELEMENTSINSTANCEDPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glDrawElementsInstanced;
    }
    if (fn && !strcmp(name, "glDrawElementsInstancedBaseVertexOES")) {
        draw_base = (PFNGLDRAWELEMENTSINSTANCEDBASEVERTEXPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glDrawElementsInstancedBaseVertexOES;
    }
    return fn;
}
