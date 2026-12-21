// Negative GLES state probes. Never read the output of a rejected query.
namespace {
bool needAttribLimit = false;
void GL_APIENTRY probeAttribLimit(GLenum pname, GLint *out) {
    gl<decltype(&glGetIntegerv)>("glGetIntegerv")(pname, out);
    if (needAttribLimit && pname == GL_MAX_VERTEX_ATTRIBS && out) {
        Packet(0x3f, pname, token, noErrors, uint64_t(1), *out);
        needAttribLimit = false;
    }
}
#define ATTRIB_QUERY(fn, op, type)                                                             \
    void GL_APIENTRY probe##fn(GLuint index, GLenum pname, type *out) {                         \
        gl<decltype(&fn)>(#fn)(index, pname, out);                                              \
        if (!commands()) return;                                                                \
        GLint limit = state(GL_MAX_VERTEX_ATTRIBS);                                             \
        if (!out || limit <= 0 || (pname != GL_INVALID_INDEX && index != GLuint(limit))) return;\
        event(0x120u, uint32_t(op), index, pname, limit);                                       \
        awaitingProbeError = true;                                                              \
        needAttribLimit = pname == GL_INVALID_INDEX;                                            \
    }
ATTRIB_QUERY(glGetVertexAttribPointerv, 0x4d, void *)
ATTRIB_QUERY(glGetVertexAttribfv, 0x4e, GLfloat)
ATTRIB_QUERY(glGetVertexAttribiv, 0x4f, GLint)
ATTRIB_QUERY(glGetVertexAttribIiv, 0xc6, GLint)
ATTRIB_QUERY(glGetVertexAttribIuiv, 0xc7, GLuint)
#undef ATTRIB_QUERY

GLint GL_APIENTRY probeFragLocation(GLuint program, const GLchar *name) {
    GLint result = gl<decltype(&glGetFragDataLocation)>("glGetFragDataLocation")(program, name);
    if (commands()) {
        if (!name || std::strcmp(name, "gl_FragColor") || result != -1)
            event(0x105u);
        else {
            event(0x120u, 0xb6u, program, result, 0u);
            awaitingProbeError = true;
        }
    }
    return result;
}

Proc vertexStateHook(const char *name, const char *probe) {
    if (!std::strcmp(probe, "get_frag_data_location") && !std::strcmp(name, "glGetFragDataLocation"))
        return reinterpret_cast<Proc>(probeFragLocation);
    if (std::strncmp(probe, "get_vertex_attrib", 17)) return nullptr;
    if (!std::strcmp(name, "glGetIntegerv")) return reinterpret_cast<Proc>(probeAttribLimit);
#define ATTRIB_HOOK(fn) if (!std::strcmp(name, #fn)) return reinterpret_cast<Proc>(probe##fn)
    ATTRIB_HOOK(glGetVertexAttribPointerv);
    ATTRIB_HOOK(glGetVertexAttribfv);
    ATTRIB_HOOK(glGetVertexAttribiv);
    ATTRIB_HOOK(glGetVertexAttribIiv);
    ATTRIB_HOOK(glGetVertexAttribIuiv);
#undef ATTRIB_HOOK
    return nullptr;
}
} // namespace
