// PVRCarbon 2026 R2 cannot record the unused arrays on these negative
// query and transform feedback probes. Keep counts and modes unchanged. Use the limit
// returned to the application itself; never issue additional GL queries.
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <GLES3/gl31.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static PFNGLDELETETRANSFORMFEEDBACKSPROC delete_feedback;
static PFNGLDELETEQUERIESPROC delete_queries;
static PFNGLTRANSFORMFEEDBACKVARYINGSPROC feedback_varyings;
static PFNGLGETINTEGERVPROC get_integer;
static _Thread_local GLint maximum = -1;

void GL_APIENTRY glGetIntegerv(GLenum pname, GLint *value) {
    if (!get_integer)
        get_integer = (PFNGLGETINTEGERVPROC)dlsym(RTLD_NEXT, "glGetIntegerv");
    if (!get_integer)
        abort();
    get_integer(pname, value);
    if (pname == GL_MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS && value)
        maximum = *value;
}

void GL_APIENTRY glDeleteQueries(GLsizei n, const GLuint *ids) {
    if (!delete_queries)
        delete_queries = (PFNGLDELETEQUERIESPROC)dlsym(RTLD_NEXT, "glDeleteQueries");
    if (!delete_queries)
        abort();
    if (n == -1 && ids) {
        fprintf(stderr, "GLES debug probe: glDeleteQueries(-1) unused array set to NULL\n");
        ids = NULL;
    }
    delete_queries(n, ids);
}

void GL_APIENTRY glDeleteTransformFeedbacks(GLsizei n, const GLuint *ids) {
    if (!delete_feedback)
        delete_feedback = (PFNGLDELETETRANSFORMFEEDBACKSPROC)dlsym(RTLD_NEXT, "glDeleteTransformFeedbacks");
    if (!delete_feedback)
        abort();
    if (n == -1 && ids) {
        fprintf(stderr, "GLES debug probe: glDeleteTransformFeedbacks(-1) unused array set to NULL\n");
        ids = NULL;
    }
    delete_feedback(n, ids);
}

void GL_APIENTRY glTransformFeedbackVaryings(GLuint program, GLsizei n, const GLchar *const *names, GLenum mode) {
    if (!feedback_varyings)
        feedback_varyings = (PFNGLTRANSFORMFEEDBACKVARYINGSPROC)dlsym(RTLD_NEXT, "glTransformFeedbackVaryings");
    if (!feedback_varyings)
        abort();
    if (names && (n == -1 || (mode == GL_SEPARATE_ATTRIBS && maximum > 0 && n > 0 && n - 1 == maximum))) {
        fprintf(stderr, "GLES debug probe: glTransformFeedbackVaryings(%d) unused array set to NULL\n", n);
        names = NULL;
    }
    feedback_varyings(program, n, names, mode);
}
__eglMustCastToProperFunctionPointerType EGLAPIENTRY eglGetProcAddress(const char *name) {
    PFNEGLGETPROCADDRESSPROC lookup = (PFNEGLGETPROCADDRESSPROC)dlsym(RTLD_NEXT, "eglGetProcAddress");
    if (!lookup)
        abort();
    __eglMustCastToProperFunctionPointerType fn = lookup(name);
    if (fn && !strcmp(name, "glDeleteQueries")) {
        delete_queries = (PFNGLDELETEQUERIESPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glDeleteQueries;
    }
    if (fn && !strcmp(name, "glDeleteTransformFeedbacks")) {
        delete_feedback = (PFNGLDELETETRANSFORMFEEDBACKSPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glDeleteTransformFeedbacks;
    }
    if (fn && !strcmp(name, "glTransformFeedbackVaryings")) {
        feedback_varyings = (PFNGLTRANSFORMFEEDBACKVARYINGSPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glTransformFeedbackVaryings;
    }
    if (fn && !strcmp(name, "glGetIntegerv")) {
        get_integer = (PFNGLGETINTEGERVPROC)fn;
        return (__eglMustCastToProperFunctionPointerType)glGetIntegerv;
    }
    return fn;
}
