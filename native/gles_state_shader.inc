// Only intercept the specific negative query requested by the state probe.
// A rejected query leaves output memory undefined. Capture pointer presence
// and the application-observed error, never bytes from those outputs.
namespace {
void shaderQueryEvent(GLuint op, GLuint key, GLuint arg, bool outputs) {
    if (!commands()) return;
    if (!outputs || awaitingProbeError) {
        event(0x105u);
        return;
    }
    GLuint kind = 0;
    if (op != 0x44 && key != GL_INVALID_INDEX) {
        if (gl<decltype(&glIsShader)>("glIsShader")(key)) kind = 1;
        else if (gl<decltype(&glIsProgram)>("glIsProgram")(key)) kind = 2;
    }
    event(0x11du, op, key, arg, kind);
    awaitingProbeError = true;
}

void GL_APIENTRY shaderCompilerState(GLenum pname, GLboolean *out) {
    gl<decltype(&glGetBooleanv)>("glGetBooleanv")(pname, out);
    if (commands() && pname == GL_SHADER_COMPILER && out)
        Packet(0x3a, pname, token, noErrors, uint64_t(1), uint32_t(*out));
}

#define SHADER_STATE_QUERY(fn, op, decl, args, outputs)                  \
    void GL_APIENTRY state##fn decl {                                  \
        gl<decltype(&fn)>(#fn) args;                                    \
        shaderQueryEvent(op, key, arg, outputs);                        \
    }
SHADER_STATE_QUERY(glGetAttachedShaders, 0x38, (GLuint key, GLsizei arg, GLsizei *n, GLuint *p),
                   (key, arg, n, p), n && p)
SHADER_STATE_QUERY(glGetShaderiv, 0x46, (GLuint key, GLenum arg, GLint *p), (key, arg, p), p)
SHADER_STATE_QUERY(glGetProgramiv, 0x41, (GLuint key, GLenum arg, GLint *p), (key, arg, p), p)
SHADER_STATE_QUERY(glGetShaderPrecisionFormat, 0x44, (GLenum key, GLenum arg, GLint *r, GLint *p),
                   (key, arg, r, p), r && p)
SHADER_STATE_QUERY(glGetShaderSource, 0x45, (GLuint key, GLsizei arg, GLsizei *n, GLchar *p),
                   (key, arg, n, p), n && p)
SHADER_STATE_QUERY(glGetShaderInfoLog, 0x43, (GLuint key, GLsizei arg, GLsizei *n, GLchar *p),
                   (key, arg, n, p), n && p)
SHADER_STATE_QUERY(glGetProgramInfoLog, 0x40, (GLuint key, GLsizei arg, GLsizei *n, GLchar *p),
                   (key, arg, n, p), n && p)
#undef SHADER_STATE_QUERY

Proc stateShaderHook(const char *name) {
    const char *probe = std::getenv("MTK_GLES_STATE_PROBE");
    if (!probe) return nullptr;
    if (!std::strcmp(name, "glGetBooleanv") &&
        (!std::strcmp(probe, "get_shaderiv") || !std::strcmp(probe, "get_shader_precision_format")))
        return reinterpret_cast<Proc>(shaderCompilerState);
#define SHADER_STATE_HOOK(fn, test)                                     \
    if (!std::strcmp(name, #fn) && !std::strcmp(probe, test))           \
        return reinterpret_cast<Proc>(state##fn)
    SHADER_STATE_HOOK(glGetAttachedShaders, "get_attached_shaders");
    SHADER_STATE_HOOK(glGetShaderiv, "get_shaderiv");
    SHADER_STATE_HOOK(glGetProgramiv, "get_programiv");
    SHADER_STATE_HOOK(glGetShaderPrecisionFormat, "get_shader_precision_format");
    SHADER_STATE_HOOK(glGetShaderSource, "get_shader_source");
    SHADER_STATE_HOOK(glGetShaderInfoLog, "get_shader_info_log");
    SHADER_STATE_HOOK(glGetProgramInfoLog, "get_program_info_log");
#undef SHADER_STATE_HOOK
    return nullptr;
}
} // namespace
