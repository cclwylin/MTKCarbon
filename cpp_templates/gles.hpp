// Standalone Mesa EGL pbuffer. The exported commands and shaders are in init.cpp and roi.cpp.
#pragma once
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl32.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <vector>

inline void check(bool ok, const char *where) {
    if (!ok) throw std::runtime_error(where);
}

inline GLfloat floatFromBits(std::uint32_t bits) {
    GLfloat value;
    static_assert(sizeof(value) == sizeof(bits));
    std::memcpy(&value, &bits, sizeof(value));
    return value;
}

struct Pbuffer {
    EGLDisplay display = eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA, nullptr, nullptr);
    EGLSurface surface;
    EGLContext context;

    Pbuffer(int w, int h, EGLint version, const EGLint *attributes) {
        check(display && eglInitialize(display, nullptr, nullptr) && eglBindAPI(EGL_OPENGL_ES_API),
              "EGL surfaceless initialization failed");
        EGLConfig config;
        EGLint count;
        check(eglChooseConfig(display, attributes, &config, 1, &count) && count == 1,
              "no matching EGL config");
        const EGLint size[] = {EGL_WIDTH, w, EGL_HEIGHT, h, EGL_NONE};
        const EGLint options[] = {EGL_CONTEXT_CLIENT_VERSION, version, EGL_NONE};
        surface = eglCreatePbufferSurface(display, config, size);
        context = eglCreateContext(display, config, EGL_NO_CONTEXT, options);
        check(surface && context && eglMakeCurrent(display, surface, surface, context),
              "EGL pbuffer or context creation failed");
    }

    ~Pbuffer() {
        eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        eglDestroyContext(display, context);
        eglDestroySurface(display, surface);
        eglTerminate(display);
    }
};

inline void checkShader(GLuint object, bool program) {
    GLint success = 0;
    if (program) glGetProgramiv(object, GL_LINK_STATUS, &success);
    else glGetShaderiv(object, GL_COMPILE_STATUS, &success);
    if (!success) {
        GLchar log[4096] = {};
        if (program) glGetProgramInfoLog(object, sizeof(log), nullptr, log);
        else glGetShaderInfoLog(object, sizeof(log), nullptr, log);
        std::fprintf(stderr, "%s\n", log);
        throw std::runtime_error(program ? "link failed" : "shader compilation failed");
    }
}

inline std::vector<GLubyte> loadData(const char *path, size_t size) {
    std::ifstream file(path, std::ios::binary);
    std::vector<GLubyte> bytes(size);
    check(file.read(reinterpret_cast<char *>(bytes.data()), size) && file.peek() == EOF, path);
    return bytes;
}
