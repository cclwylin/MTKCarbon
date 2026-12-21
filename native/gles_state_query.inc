// The state tests call glGetError immediately after each rejected getter.
// Never read the getter's destination or poll the driver in the recorder.
static void stateQueryEvent(uint32_t op, bool outputs, uint32_t a, uint32_t b,
                            uint32_t c = 0, uint32_t d = 0) {
    if (!commands()) return;
    if (!outputs || awaitingProbeError) {
        event(0x105u);
        return;
    }
    event(0x121u, op, a, b, c, d);
    awaitingProbeError = true;
}
static void GL_APIENTRY stateInternalFormat(GLenum t, GLenum fmt, GLenum pname, GLsizei n, GLint *out) {
    gl<decltype(&glGetInternalformativ)>("glGetInternalformativ")(t, fmt, pname, n, out);
    stateQueryEvent(0xba, out, t, fmt, pname, uint32_t(n));
}
static void GL_APIENTRY stateQuery(GLenum target, GLenum pname, GLint *out) {
    gl<decltype(&glGetQueryiv)>("glGetQueryiv")(target, pname, out);
    // Context reset also checks GL_CURRENT_QUERY on valid targets.
    if (target == UINT32_MAX || pname == UINT32_MAX)
        stateQueryEvent(0xbd, out, target, pname);
}
static void GL_APIENTRY stateQueryObject(GLuint id, GLenum pname, GLuint *out) {
    gl<decltype(&glGetQueryObjectuiv)>("glGetQueryObjectuiv")(id, pname, out);
    stateQueryEvent(0xbc, out, id, pname);
}
static void GL_APIENTRY stateSync(GLsync fence, GLenum pname, GLsizei size, GLsizei *length, GLint *out) {
    gl<decltype(&glGetSynciv)>("glGetSynciv")(fence, pname, size, length, out);
    stateQueryEvent(0xc1, length && out && (!fence || fence == probeFence),
                    fence ? 1u : 0u, pname, uint32_t(size));
}
static Proc stateQueryHook(const char *name, const char *probe) {
    if (!std::strcmp(probe, "get_internalformativ") && !std::strcmp(name, "glGetInternalformativ"))
        return reinterpret_cast<Proc>(stateInternalFormat);
    if (!std::strcmp(probe, "get_queryiv") && !std::strcmp(name, "glGetQueryiv"))
        return reinterpret_cast<Proc>(stateQuery);
    if (!std::strcmp(probe, "get_query_objectuiv") && !std::strcmp(name, "glGetQueryObjectuiv"))
        return reinterpret_cast<Proc>(stateQueryObject);
    if (!std::strcmp(probe, "get_synciv")) {
        if (!std::strcmp(name, "glGetSynciv")) return reinterpret_cast<Proc>(stateSync);
        if (!std::strcmp(name, "glFenceSync")) return reinterpret_cast<Proc>(glFenceSync);
        if (!std::strcmp(name, "glDeleteSync")) return reinterpret_cast<Proc>(glDeleteSync);
    }
    return nullptr;
}
