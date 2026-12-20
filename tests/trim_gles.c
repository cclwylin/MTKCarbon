#if 0
# Run "make gles && bash tests/trim_gles.c" with Mesa, EGL and GLES2 development files.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror "$0" -lEGL -lGLESv2 -o "$work/app"
cd "$work"
export EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 LP_NUM_THREADS=1
./app --all > all.rgba
./app --middle > middle.rgba
"$root/MTKCarbon" record --profile gles --frames 3 --rgba live.rgba -o in.pvrcbn -- ./app
cmp all.rgba live.rgba
"$root/MTKCarbon" trim in.pvrcbn --frame 1-2 -o frames.pvrcbn
"$root/MTKCarbon" play frames.pvrcbn --profile gles --frames 2 -o frames.rgba
dd if=all.rgba bs=57600 skip=1 count=2 status=none | cmp - frames.rgba
"$root/MTKCarbon" trim in.pvrcbn --frame 1 --draw 1 -o one.pvrcbn
"$root/MTKCarbon" play one.pvrcbn --profile gles -o one.rgba
dd if=middle.rgba bs=57600 skip=1 count=1 status=none | cmp - one.rgba
if cmp -s all.rgba middle.rgba; then echo "missing draw difference" >&2; exit 1; fi
exit 0
#endif

// Three separate triangles per frame. Reference mode omits the two outside
// draws at the source. The captured mode never calls glReadPixels.
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdio.h>
#include <string.h>

#define CHECK(test) do { if (!(test)) { fprintf(stderr, "Failed %s\n", #test); return 1; } } while (0)

static GLuint shader(GLenum type, const char *source) {
    GLuint handle = glCreateShader(type);
    glShaderSource(handle, 1, &source, NULL);
    glCompileShader(handle);
    return handle;
}

int main(int argc, char **argv) {
    const int middle = argc == 2 && !strcmp(argv[1], "--middle");
    CHECK(argc == 1 || middle || (argc == 2 && !strcmp(argv[1], "--all")));
    const EGLint config[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 24, EGL_STENCIL_SIZE, 8, EGL_NONE
    };
    const EGLint size[] = {EGL_WIDTH, 160, EGL_HEIGHT, 90, EGL_NONE};
    const EGLint version[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    EGLDisplay display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    CHECK(display != EGL_NO_DISPLAY && eglInitialize(display, NULL, NULL));
    EGLConfig selected;
    EGLint count;
    CHECK(eglChooseConfig(display, config, &selected, 1, &count) && count == 1);
    EGLSurface surface = eglCreatePbufferSurface(display, selected, size);
    EGLContext context = eglCreateContext(display, selected, EGL_NO_CONTEXT, version);
    CHECK(surface != EGL_NO_SURFACE && context != EGL_NO_CONTEXT);
    CHECK(eglMakeCurrent(display, surface, surface, context));
    const GLuint vs = shader(GL_VERTEX_SHADER, "attribute vec4 V; void main(){ gl_Position = V; }");
    const GLuint fs = shader(GL_FRAGMENT_SHADER,
        "precision mediump float; void main(){ gl_FragColor=vec4(1,0,0,1); }");
    GLuint program = glCreateProgram();
    glAttachShader(program, vs);
    glAttachShader(program, fs);
    glBindAttribLocation(program, 0, "V");
    glLinkProgram(program);
    glUseProgram(program);
    const GLfloat points[] = {0, 0.75f, -0.9f, -0.8f, 0.9f, -0.8f};
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, points);
    glEnableVertexAttribArray(0);
    for (int f = 0; f < 3; ++f) {
        glViewport(0, 0, 160, 90);
        glClearColor((f + 1) / 32.f, (25 - f) / 32.f, f * .25f, (f + 1) / 8.f);
        glClear(GL_COLOR_BUFFER_BIT);
        for (int i = 0; i < 3; ++i) {
            glViewport(50 * i, 0, 48, 90);
            if (!middle || i == 1) glDrawArrays(GL_TRIANGLES, 0, 3);
        }
        if (argc == 2) {
            unsigned char rgba[160 * 90 * 4];
            glReadPixels(0, 0, 160, 90, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
            CHECK(fwrite(rgba, 1, sizeof(rgba), stdout) == sizeof(rgba));
        }
        CHECK(glGetError() == GL_NO_ERROR);
        CHECK(eglSwapBuffers(display, surface));
    }
    CHECK(eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT));
    CHECK(eglDestroyContext(display, context));
    CHECK(eglDestroySurface(display, surface));
    CHECK(eglTerminate(display));
}
