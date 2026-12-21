// Exercise the real draw packet writer with deterministic GLES client arrays.
#if !__has_include(<EGL/egl.h>) || !__has_include(<GLES3/gl32.h>)
int main() { return 77; }
#else
#include <EGL/egl.h>
#include <GLES3/gl32.h>
#include <cstdlib>
#include <cstring>

namespace {
bool es3 = true;
GLint divisor = 1, enabled = 1;
GLubyte vertices[128];

const GLubyte *GL_APIENTRY version(GLenum key) {
    if (key != GL_VERSION) std::abort();
    return reinterpret_cast<const GLubyte *>(es3 ? "OpenGL ES 3.0" : "OpenGL ES 2.0");
}
void GL_APIENTRY integer(GLenum key, GLint *out) {
    if (key == GL_MAX_VERTEX_ATTRIBS) *out = 2;
    else if (key == GL_ELEMENT_ARRAY_BUFFER_BINDING) *out = 0;
    else std::abort();
}
void GL_APIENTRY attribute(GLuint i, GLenum key, GLint *out) {
    switch (key) {
    case GL_VERTEX_ATTRIB_ARRAY_ENABLED: *out = i < GLuint(enabled); break;
    case GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING: *out = 0; break;
    case GL_VERTEX_ATTRIB_ARRAY_TYPE: *out = GL_UNSIGNED_SHORT; break;
    case GL_VERTEX_ATTRIB_ARRAY_SIZE: *out = 4; break;
    case GL_VERTEX_ATTRIB_ARRAY_STRIDE: *out = i ? 12 : 0; break;
    case GL_VERTEX_ATTRIB_ARRAY_DIVISOR:
        if (!es3) std::abort();
        *out = i ? 0 : divisor;
        break;
    default: std::abort();
    }
}
void GL_APIENTRY pointer(GLuint, GLenum key, void **out) {
    if (key != GL_VERTEX_ATTRIB_ARRAY_POINTER) std::abort();
    *out = vertices;
}
GLboolean GL_APIENTRY isEnabled(GLenum key) {
    if (key != GL_PRIMITIVE_RESTART_FIXED_INDEX) std::abort();
    return GL_FALSE;
}

using Entry = __eglMustCastToProperFunctionPointerType;
Entry EGLAPIENTRY lookup(const char *name) {
    if (!std::strcmp(name, "glGetString")) return reinterpret_cast<Entry>(version);
    if (!std::strcmp(name, "glGetIntegerv")) return reinterpret_cast<Entry>(integer);
    if (!std::strcmp(name, "glGetVertexAttribiv")) return reinterpret_cast<Entry>(attribute);
    if (!std::strcmp(name, "glGetVertexAttribPointerv")) return reinterpret_cast<Entry>(pointer);
    if (!std::strcmp(name, "glIsEnabled")) return reinterpret_cast<Entry>(isEnabled);
    std::abort();
}
template <class T> T host(const char *);
template <> decltype(&eglGetProcAddress) host(const char *name) {
    if (std::strcmp(name, "eglGetProcAddress")) std::abort();
    return lookup;
}
}  // namespace

#include "../native/gles_layer.cpp"

int main() {
    for (unsigned i = 0; i < sizeof(vertices); ++i) vertices[i] = i;
    graphics = true;
    drawArrays(GL_POINTS, 7, 5);
    enabled = 2;
    drawArrays(GL_POINTS, 2, 2);
    const GLubyte indices[] = {5, 3};
    drawRangeElements(GL_POINTS, 3, 5, 2, GL_UNSIGNED_BYTE, indices);
    divisor = 2;
    drawArrays(GL_POINTS, 2, 2, 5);
    es3 = false;
    enabled = 1;
    drawArrays(GL_POINTS, 2, 2);
}
#endif
