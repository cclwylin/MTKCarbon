// One indexed quad with an 8x4 texture. --read emits the native reference frame.
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdio.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "Failed: %s\n", #x); return 1; } } while (0)

static GLuint shader(GLenum type, const char *source) {
    GLuint id = glCreateShader(type);
    glShaderSource(id, 1, &source, NULL);
    glCompileShader(id);
    return id;
}

int main(int argc, char **argv) {
    CHECK(argc == 1 || (argc == 2 && !strcmp(argv[1], "--read")));
    enum { width = 160, height = 90 };
    const EGLint cfg[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 24, EGL_STENCIL_SIZE, 8, EGL_NONE
    };
    const EGLint size[] = {EGL_WIDTH, width, EGL_HEIGHT, height, EGL_NONE};
    const EGLint version[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    EGLDisplay d = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    CHECK(d != EGL_NO_DISPLAY && eglInitialize(d, NULL, NULL));
    EGLConfig config;
    EGLint count;
    CHECK(eglChooseConfig(d, cfg, &config, 1, &count) && count == 1);
    EGLSurface s = eglCreatePbufferSurface(d, config, size);
    EGLContext c = eglCreateContext(d, config, EGL_NO_CONTEXT, version);
    CHECK(s != EGL_NO_SURFACE && c != EGL_NO_CONTEXT && eglMakeCurrent(d, s, s, c));

    GLuint program = glCreateProgram();
    glAttachShader(program, shader(GL_VERTEX_SHADER,
        "attribute vec2 p; varying vec2 uv;\n"
        "void main(){ uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }"));
    glAttachShader(program, shader(GL_FRAGMENT_SHADER,
        "precision mediump float; varying vec2 uv; uniform sampler2D image; uniform vec4 tint;\n"
        "void main(){ gl_FragColor = texture2D(image, uv) * tint; }"));
    glBindAttribLocation(program, 0, "p");
    glLinkProgram(program);
    glUseProgram(program);
    glUniform1i(glGetUniformLocation(program, "image"), 0);
    glUniform4f(glGetUniformLocation(program, "tint"), 1.f, .5f, .75f, 1.f);

    const GLubyte colors[4][4] = {{255,0,0,255}, {0,255,0,255}, {0,0,255,255}, {255,255,255,255}};
    GLubyte rgba[4][8][4];
    for (int y = 0; y < 4; ++y)
        for (int x = 0; x < 8; ++x)
            memcpy(rgba[y][x], colors[(y / 2) * 2 + x / 4], 4);
    GLuint texture;
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 8, 4, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);

    const GLfloat vertices[] = {-1,-1, 1,-1, 1,1, -1,1};
    const GLushort indices[] = {0,1,2, 0,2,3};
    GLuint buffers[2];
    glGenBuffers(2, buffers);
    glBindBuffer(GL_ARRAY_BUFFER, buffers[0]);
    glBufferData(GL_ARRAY_BUFFER, sizeof(vertices), vertices, GL_STATIC_DRAW);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, NULL);
    glEnableVertexAttribArray(0);
    glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, buffers[1]);
    glBufferData(GL_ELEMENT_ARRAY_BUFFER, sizeof(indices), indices, GL_STATIC_DRAW);
    glViewport(8, 5, width - 16, height - 10);
    glClearColor(.125f, .25f, .375f, 1.f);
    glClear(GL_COLOR_BUFFER_BIT);
    glDrawElements(GL_TRIANGLES, 6, GL_UNSIGNED_SHORT, NULL);
    if (argc == 2) {
        GLubyte pixels[width * height * 4];
        glReadPixels(0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE, pixels);
        CHECK(fwrite(pixels, 1, sizeof(pixels), stdout) == sizeof(pixels));
    }
    CHECK(glGetError() == GL_NO_ERROR && eglSwapBuffers(d, s));
    CHECK(eglMakeCurrent(d, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT));
    CHECK(eglDestroyContext(d, c) && eglDestroySurface(d, s) && eglTerminate(d));
    return 0;
}
