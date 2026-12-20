int main(int argc, char **argv) {
    const bool offscreen = argc == 4 && std::strcmp(argv[3], "--offscreen") == 0;
    // Trim replays an entire source of unknown duration, while the observer
    // only samples through the last requested present.
    const bool entire = argc == 4 && std::strcmp(argv[3], "--all-presents") == 0;
    const auto *requested = std::getenv("MTK_RGBA_FRAMES");
    const unsigned long frames = requested ? std::strtoul(requested, nullptr, 10) : 1;
    if ((argc != 3 && !offscreen && !entire) || !frames || frames > 1000)
        return 2;
    try {
        Stream s(argv[1], argv[2]);
        s.init();
        const bool verbose = std::getenv("MTK_VERBOSE") != nullptr;
        unsigned calls = 0;
        try {
            while (s.position < s.code.size()) {
                s.temporaries.clear();
                s.allocated = 0;
                s.start = s.position;
                s.op = s.get<uint32_t>();
                s.name = "query/internal";
                if (verbose)
                    std::fprintf(stderr, "%u @%zu %08x\n", calls, s.start, s.op);
                replay(s, s.op);
                s.require(++calls <= 500000, "excessive call count");
            }
            s.require((entire ? s.presents >= frames : s.presents == (offscreen ? 0u : frames)) &&
                          s.instanceOf.empty() && s.owners.empty() &&
                          s.data.peek() == EOF,
                      "incomplete stream");
        } catch (...) {
            std::fprintf(stderr, "MTKCarbon: call %u %08x %s, offset %zu, stopped at %zu: ", calls, s.op,
                         s.name, s.start, s.position);
            throw;
        }
        std::fprintf(stderr, "MTKCarbon: replayed %u records, %u presents\n", calls, s.presents);
    } catch (const std::exception &e) {
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
    return 0;
}
