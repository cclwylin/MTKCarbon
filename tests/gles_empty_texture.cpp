// Exercise the actual GLES packet writer without dereferencing client pixels.
#if !__has_include(<EGL/egl.h>) || !__has_include(<GLES3/gl32.h>)
int main() { return 77; }
#else
#include <EGL/egl.h>
#include <GLES3/gl32.h>
#include <cstdlib>
#include <cstring>

namespace {
void GL_APIENTRY integer(GLenum key, GLint *out) {
    switch (key) {
    case GL_MAX_TEXTURE_SIZE:
    case GL_MAX_CUBE_MAP_TEXTURE_SIZE: *out = 8192; break;
    case GL_TEXTURE_BINDING_2D: *out = 7; break;
    case GL_PIXEL_UNPACK_BUFFER_BINDING:
    case GL_UNPACK_ROW_LENGTH:
    case GL_UNPACK_SKIP_ROWS:
    case GL_UNPACK_SKIP_PIXELS: *out = 0; break;
    default: std::abort();
    }
}
void GL_APIENTRY image(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void *) {}
void GL_APIENTRY copyImage(GLenum, GLint, GLenum, GLint, GLint, GLsizei, GLsizei, GLint) {}
void GL_APIENTRY copyPart(GLenum, GLint, GLint, GLint, GLint, GLint, GLsizei, GLsizei) {}

using Entry = __eglMustCastToProperFunctionPointerType;
Entry EGLAPIENTRY lookup(const char *name) {
    if (!std::strcmp(name, "glGetIntegerv")) return reinterpret_cast<Entry>(integer);
    if (!std::strcmp(name, "glTexImage2D")) return reinterpret_cast<Entry>(image);
    if (!std::strcmp(name, "glCopyTexImage2D")) return reinterpret_cast<Entry>(copyImage);
    if (!std::strcmp(name, "glCopyTexSubImage2D")) return reinterpret_cast<Entry>(copyPart);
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
    const void *dummy = reinterpret_cast<const void *>(1);
    auto levels = texture2D(7);
    for (auto [w, h] : {std::pair{0, 0}, std::pair{0, 8}, std::pair{16, 0}}) {
        (*levels)[1] = {64, 64, true};
        glTexImage2D(GL_TEXTURE_2D, 1, GL_RGBA, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, dummy);
        auto &level = levels->at(1);
        if (level.width != w || level.height != h || level.uploaded) std::abort();
    }
    glTexImage2D(GL_TEXTURE_CUBE_MAP_POSITIVE_X, 0, GL_RGBA, 0, 0, 0, GL_RGBA, GL_UNSIGNED_BYTE, dummy);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 0, 0, 0, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
    glCopyTexImage2D(GL_TEXTURE_2D, 1, GL_RGBA, 2, 3, 16, 8, 0);
    glCopyTexSubImage2D(GL_TEXTURE_2D, 1, 4, 5, 6, 7, 8, 2);
    auto &level = levels->at(1);
    if (level.width != 16 || level.height != 8 || level.uploaded) std::abort();
}
#endif
