// Negative state coverage. Never consume a pending GL error or read a
// rejected query's output. The app supplies the error through probeGetError.
namespace {
void rejectedState(uint32_t op, GLenum a, GLuint b = 0, GLuint limit = 0) {
    if (!commands()) return;
    if (awaitingProbeError) {
        event(0x105u);
        return;
    }
    event(0x11cu, op, a, b, limit);
    awaitingProbeError = true;
}

// Keep boundary queries from the test, excluding extension enumeration
// during initialization. The extension count varies across recorders.
bool needStateLimit = false;
bool checkStateLimit = false;
void GL_APIENTRY stateGetIntegerv(GLenum key, GLint *out) {
    gl<decltype(&glGetIntegerv)>("glGetIntegerv")(key, out);
    if (!commands() || !out) return;
    if (key == UINT32_MAX)
        rejectedState(0x3f, key);
    else if (needStateLimit && (key == GL_NUM_EXTENSIONS || key == GL_MAX_UNIFORM_BUFFER_BINDINGS ||
                               key == GL_MAX_SHADER_STORAGE_BUFFER_BINDINGS)) {
        Packet(0x3f, key, token, noErrors, uint64_t(1), *out);
        checkStateLimit = key != GL_NUM_EXTENSIONS;
        needStateLimit = false;
    }
}

#define STATE_GET(fn, type, op)                                                                   \
    void GL_APIENTRY state##fn(GLenum key, type *out) {                                          \
        gl<decltype(&gl##fn)>("gl" #fn)(key, out);                                                 \
        if (out && key == UINT32_MAX) rejectedState(op, key);                                     \
    }
STATE_GET(GetBooleanv, GLboolean, 0x3a)
STATE_GET(GetFloatv, GLfloat, 0x3d)
STATE_GET(GetInteger64v, GLint64, 0xb8)
#undef STATE_GET

// Limit values are queried internally only with valid pnames. These calls
// cannot replace the application's own error check.
GLuint stateQueryLimit(GLenum key) {
    switch (key) {
    case GL_UNIFORM_BUFFER_START:
    case GL_UNIFORM_BUFFER_BINDING: return state(GL_MAX_UNIFORM_BUFFER_BINDINGS);
    case GL_SHADER_STORAGE_BUFFER_START:
    case GL_SHADER_STORAGE_BUFFER_SIZE:
    case GL_SHADER_STORAGE_BUFFER_BINDING: return state(GL_MAX_SHADER_STORAGE_BUFFER_BINDINGS);
    case GL_ARRAY_BUFFER: return state(GL_ARRAY_BUFFER_BINDING);
    case GL_RENDERBUFFER: return state(GL_RENDERBUFFER_BINDING);
    default: return 0;
    }
}

#define STATE_QUERY(fn, type, op, condition)                                                     \
    void GL_APIENTRY state##fn(GLenum key, GLuint arg, type *out) {                               \
        gl<decltype(&gl##fn)>("gl" #fn)(key, arg, out);                                            \
        if (commands() && out && (condition))                                                      \
            rejectedState(op, key, arg, stateQueryLimit(key));                                     \
        if (commands() && (op == 0xb9 || op == 0xb7 || op == 0x102))                               \
            needStateLimit = key == UINT32_MAX || key == GL_UNIFORM_BUFFER_BINDING ||               \
                             key == GL_UNIFORM_BUFFER_START;                                     \
    }
STATE_QUERY(GetBooleani_v, GLboolean, 0x102, key == UINT32_MAX || key == GL_UNIFORM_BUFFER_BINDING)
STATE_QUERY(GetIntegeri_v, GLint, 0xb9, key == UINT32_MAX || key == GL_UNIFORM_BUFFER_BINDING ||
            key == GL_SHADER_STORAGE_BUFFER_BINDING)
STATE_QUERY(GetInteger64i_v, GLint64, 0xb7, key == UINT32_MAX || key == GL_UNIFORM_BUFFER_START ||
            key == GL_SHADER_STORAGE_BUFFER_START || key == GL_SHADER_STORAGE_BUFFER_SIZE)
STATE_QUERY(GetTexParameteriv, GLint, 0x49, key == UINT32_MAX || arg == UINT32_MAX)
STATE_QUERY(GetTexParameterfv, GLfloat, 0x48, key == UINT32_MAX || arg == UINT32_MAX)
STATE_QUERY(GetTexParameterIiv, GLint, 0x215, key == UINT32_MAX || arg == UINT32_MAX)
STATE_QUERY(GetTexParameterIuiv, GLuint, 0x216, key == UINT32_MAX || arg == UINT32_MAX)
STATE_QUERY(GetBufferParameteriv, GLint, 0x3b, key == UINT32_MAX || arg == UINT32_MAX ||
            (key == GL_ARRAY_BUFFER && arg == GL_BUFFER_SIZE && !state(GL_ARRAY_BUFFER_BINDING)))
STATE_QUERY(GetBufferParameteri64v, GLint64, 0xb4, key == UINT32_MAX || arg == UINT32_MAX ||
            (key == GL_ARRAY_BUFFER && arg == GL_BUFFER_SIZE && !state(GL_ARRAY_BUFFER_BINDING)))
STATE_QUERY(GetBufferPointerv, void *, 0x30f, key == UINT32_MAX || arg == UINT32_MAX ||
            (key == GL_ARRAY_BUFFER && arg == GL_BUFFER_MAP_POINTER && !state(GL_ARRAY_BUFFER_BINDING)))
STATE_QUERY(GetRenderbufferParameteriv, GLint, 0x42, key == UINT32_MAX || arg == UINT32_MAX ||
            (key == GL_RENDERBUFFER && arg == GL_RENDERBUFFER_WIDTH && !state(GL_RENDERBUFFER_BINDING)))
#undef STATE_QUERY

const GLubyte *GL_APIENTRY stateGetString(GLenum key) {
    auto result = gl<decltype(&glGetString)>("glGetString")(key);
    if (!result && key == UINT32_MAX) rejectedState(0x47, key);
    return result;
}
const GLubyte *GL_APIENTRY stateGetStringi(GLenum key, GLuint index) {
    auto result = gl<decltype(&glGetStringi)>("glGetStringi")(key, index);
    if (!result && commands() && (key == UINT32_MAX || key == GL_EXTENSIONS))
        rejectedState(0xc0, key, index, key == GL_EXTENSIONS ? state(GL_NUM_EXTENSIONS) : 0);
    if (!result && commands() && key == UINT32_MAX) needStateLimit = true;
    return result;
}
GLboolean GL_APIENTRY stateIsEnabled(GLenum key) {
    auto result = gl<decltype(&glIsEnabled)>("glIsEnabled")(key);
    if (!result && (key == UINT32_MAX || key == GL_TRIANGLES)) rejectedState(0x52, key);
    return result;
}
GLboolean GL_APIENTRY stateIsEnabledi(GLenum key, GLuint index) {
    auto result = gl<decltype(&glIsEnabledi)>("glIsEnabledi")(key, index);
    if (!result && (key == UINT32_MAX || key == GL_TRIANGLES || index == UINT32_MAX))
        rejectedState(0x156, key, index);
    return result;
}
void GL_APIENTRY stateHint(GLenum target, GLenum mode) {
    gl<decltype(&glHint)>("glHint")(target, mode);
    if (target == UINT32_MAX || mode == UINT32_MAX) rejectedState(0x50, target, mode);
}

Proc stateHook(const char *name, const char *probe) {
#define QUERY(suffix, fn) \
    if (!std::strcmp(probe, suffix) && !std::strcmp(name, "gl" #fn)) return reinterpret_cast<Proc>(state##fn)
    if (!std::strcmp(name, "glGetIntegerv") && (!std::strcmp(probe, "get_integeri_v") ||
        !std::strcmp(probe, "get_booleani_v") || !std::strcmp(probe, "get_integer64i_v") ||
        !std::strcmp(probe, "get_stringi")))
        return reinterpret_cast<Proc>(stateGetIntegerv);
    QUERY("get_booleanv", GetBooleanv);
    QUERY("get_floatv", GetFloatv);
    QUERY("get_integerv", GetIntegerv);
    QUERY("get_integer64v", GetInteger64v);
    QUERY("get_integeri_v", GetIntegeri_v);
    QUERY("get_integer64i_v", GetInteger64i_v);
    QUERY("get_booleani_v", GetBooleani_v);
    QUERY("get_string", GetString);
    QUERY("get_stringi", GetStringi);
    QUERY("get_tex_parameterfv", GetTexParameterfv);
    QUERY("get_tex_parameteriv", GetTexParameteriv);
    QUERY("get_tex_parameteriiv", GetTexParameterIiv);
    QUERY("get_tex_parameteriuiv", GetTexParameterIuiv);
    QUERY("get_buffer_parameteriv", GetBufferParameteriv);
    QUERY("get_buffer_parameteri64v", GetBufferParameteri64v);
    QUERY("get_buffer_pointerv", GetBufferPointerv);
    QUERY("get_renderbuffer_parameteriv", GetRenderbufferParameteriv);
    QUERY("hint", Hint);
    QUERY("is_enabled", IsEnabled);
    QUERY("is_enabledi", IsEnabledi);
#undef QUERY
    // Some dEQP builds resolve these through the equivalent OES/EXT alias.
#define ALIAS(suffix, fn, ext) \
    if (!std::strcmp(probe, suffix) && !std::strcmp(name, "gl" #fn #ext)) return reinterpret_cast<Proc>(state##fn)
    ALIAS("get_buffer_pointerv", GetBufferPointerv, OES);
    ALIAS("get_tex_parameteriiv", GetTexParameterIiv, EXT);
    ALIAS("get_tex_parameteriiv", GetTexParameterIiv, OES);
    ALIAS("get_tex_parameteriuiv", GetTexParameterIuiv, EXT);
    ALIAS("get_tex_parameteriuiv", GetTexParameterIuiv, OES);
    ALIAS("is_enabledi", IsEnabledi, OES);
    ALIAS("is_enabledi", IsEnabledi, EXT);
#undef ALIAS
    return nullptr;
}
} // namespace
