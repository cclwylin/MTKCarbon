// Only the active-resource probes request these entry points. Do not
// dereference output pointers on the negative calls or drain GL errors.
namespace {
void activeQuery(GLuint op, GLuint key, GLuint index, GLuint arg, bool valid,
                 GLuint first = 0, GLuint middle = 0, GLuint last = 0, GLint value = 0) {
    if (!commands()) return;
    if (!valid || awaitingProbeError) {
        event(0x105u);
        return;
    }
    event(0x11fu, op, key, index, arg, first, middle, last, value);
    awaitingProbeError = true;
}
void GL_APIENTRY probeActiveAttrib(GLuint p, GLuint i, GLsizei n, GLsizei *length,
                                  GLint *size, GLenum *type, GLchar *name) {
    gl<decltype(&glGetActiveAttrib)>("glGetActiveAttrib")(p, i, n, length, size, type, name);
    activeQuery(0x36, p, i, n, length && size && type && name);
}
void GL_APIENTRY probeActiveUniform(GLuint p, GLuint i, GLsizei n, GLsizei *length,
                                   GLint *size, GLenum *type, GLchar *name) {
    gl<decltype(&glGetActiveUniform)>("glGetActiveUniform")(p, i, n, length, size, type, name);
    activeQuery(0x37, p, i, n, !length && !size && !type && !name);
}
void GL_APIENTRY probeActiveUniformBlockiv(GLuint p, GLuint i, GLenum param, GLint *out) {
    gl<decltype(&glGetActiveUniformBlockiv)>("glGetActiveUniformBlockiv")(p, i, param, out);
    activeQuery(0xb2, p, i, param, out);
}
void GL_APIENTRY probeActiveUniformBlockName(GLuint p, GLuint i, GLsizei n, GLsizei *length, GLchar *name) {
    gl<decltype(&glGetActiveUniformBlockName)>("glGetActiveUniformBlockName")(p, i, n, length, name);
    activeQuery(0xb1, p, i, n, length && name);
}
void GL_APIENTRY probeUniformIndices(GLuint p, GLsizei n, const GLchar *const *names, GLuint *out) {
    gl<decltype(&glGetUniformIndices)>("glGetUniformIndices")(p, n, names, out);
    activeQuery(0xc4, p, n, 0, n == 1 && names && names[0] && !std::strcmp(names[0], "Block.blockVar") && out);
}
void GL_APIENTRY probeActiveUniformsiv(GLuint p, GLsizei n, const GLuint *indices, GLenum param, GLint *out) {
    gl<decltype(&glGetActiveUniformsiv)>("glGetActiveUniformsiv")(p, n, indices, param, out);
    if (!indices || !out || (n != 1 && n != 3)) {
        if (commands()) event(0x105u);
        return;
    }
    // The CTS also issues a successful three-index boundary control.
    // PVRCarbon 2026 R2 records only its first output.
    GLint value = 0;
    if (n == 3 && param == GL_UNIFORM_TYPE && gl<decltype(&glIsProgram)>("glIsProgram")(p)) {
        GLint count = 0;
        gl<decltype(&glGetProgramiv)>("glGetProgramiv")(p, GL_ACTIVE_UNIFORMS, &count);
        if (count > 0 && std::all_of(indices, indices + n, [count](GLuint i) { return i < GLuint(count); }))
            value = out[0];
    }
    activeQuery(0xb3, p, n, param, true, indices[0], n == 3 ? indices[1] : 0, n == 3 ? indices[2] : 0, value);
}
Proc activeQueryHook(const char *mode, const char *name) {
    if (!mode) return nullptr;
#define ACTIVE_QUERY(suffix, fn)                                                                  \
    if (!std::strcmp(mode, suffix) && !std::strcmp(name, "glGet" #fn))                             \
        return reinterpret_cast<Proc>(probe##fn)
    ACTIVE_QUERY("get_active_attrib", ActiveAttrib);
    ACTIVE_QUERY("get_active_uniform", ActiveUniform);
    ACTIVE_QUERY("get_active_uniform_blockiv", ActiveUniformBlockiv);
    ACTIVE_QUERY("get_active_uniform_block_name", ActiveUniformBlockName);
    ACTIVE_QUERY("get_active_uniformsiv", ActiveUniformsiv);
    ACTIVE_QUERY("get_uniform_indices", UniformIndices);
#undef ACTIVE_QUERY
    return nullptr;
}
}
